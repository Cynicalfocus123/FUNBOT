"""Headless UI verification for the panel prototype.

Loads every page in a real browser (Edge via CDP), runs the important flows,
collects console errors and saves full-page screenshots to mockups/preview/.

    python scripts/verify_ui.py
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websocket

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "mockups" / "preview"
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

PORT = 9333
failures: list[str] = []
console_errors: list[str] = []


def find_browser() -> str:
    for path in EDGE_CANDIDATES:
        if Path(path).exists():
            return path
    raise SystemExit("No Chromium browser found")


class CDP:
    def __init__(self, ws_url: str) -> None:
        self.ws = websocket.create_connection(ws_url, timeout=30)
        self.counter = 0
        self.events: list[dict] = []

    def send(self, method: str, params: dict | None = None):
        self.counter += 1
        # drain() lowers the socket timeout; always restore it before a call.
        self.ws.settimeout(30)
        self.ws.send(json.dumps({"id": self.counter, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.counter:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)

    def drain(self, seconds: float = 0.6) -> None:
        end = time.time() + seconds
        self.ws.settimeout(0.2)
        while time.time() < end:
            try:
                self.events.append(json.loads(self.ws.recv()))
            except websocket.WebSocketTimeoutException:
                continue
            except Exception:
                break
        for event in self.events:
            if event.get("method") == "Runtime.exceptionThrown":
                detail = event["params"]["exceptionDetails"]
                text = detail.get("exception", {}).get("description") or detail.get("text")
                console_errors.append(str(text).splitlines()[0])
            if event.get("method") == "Log.entryAdded":
                entry = event["params"]["entry"]
                if entry.get("level") == "error":
                    console_errors.append(entry.get("text", ""))
        self.events.clear()
        self.ws.settimeout(30)

    def js(self, expression: str):
        result = self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        return result.get("result", {}).get("value")

    def wait_ready(self, timeout: float = 20.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.js("document.readyState") == "complete":
                    return
            except Exception:
                pass
            time.sleep(0.15)
        raise RuntimeError("page did not finish loading")

    def navigate(self, url: str, settle: float = 1.6) -> None:
        self.send("Page.navigate", {"url": url})
        time.sleep(0.35)
        self.wait_ready()
        time.sleep(settle)
        self.drain()

    def screenshot(self, name: str, width: int = 1440, mobile: bool = False, settle: float = 0.45) -> Path:
        """Resize the viewport to the full page height, then capture it."""
        OUT.mkdir(parents=True, exist_ok=True)
        metrics = self.send("Page.getLayoutMetrics")
        height = int(metrics["contentSize"]["height"])
        height = max(600, min(height, 5000))
        self.viewport(width, height, mobile)
        time.sleep(settle)
        data = self.send("Page.captureScreenshot", {"format": "png"})["data"]
        path = OUT / name
        path.write_bytes(base64.b64decode(data))
        self.viewport(width, 1000, mobile)
        time.sleep(0.2)
        return path

    def viewport(self, width: int, height: int, mobile: bool = False) -> None:
        self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": mobile,
            },
        )


def check(label: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label} {detail}")
        failures.append(label)


def file_url(name: str, query: str = "") -> str:
    url = (ROOT / name).as_uri()
    return url + query


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    browser = find_browser()
    profile = tempfile.mkdtemp(prefix="panel-ui-")
    proc = subprocess.Popen(
        [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--hide-scrollbars",
            "--allow-file-access-from-files",
            f"--remote-debugging-port={PORT}",
            f"--user-data-dir={profile}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        version = None
        for _ in range(80):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=1) as res:
                    version = json.load(res)
                break
            except Exception:
                time.sleep(0.25)
        if not version:
            raise SystemExit("browser did not expose the debugging endpoint")

        request = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/json/new?about:blank", method="PUT"
        )
        with urllib.request.urlopen(request, timeout=5) as res:
            target = json.load(res)

        cdp = CDP(target["webSocketDebuggerUrl"])
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        cdp.send("Log.enable")
        cdp.viewport(1440, 1000)

        # ---------------------------------------------------------- landing
        print("\n[index.html]")
        cdp.navigate(file_url("index.html"))
        check("tailwind theme applied", cdp.js("getComputedStyle(document.querySelector('h1')).color") == "rgb(15, 23, 42)")
        check("10 platform blocks", cdp.js("document.querySelectorAll('#servicesGrid > div').length") == 10)
        check("navbar shows auth buttons", cdp.js("document.querySelectorAll('#navAuth a').length") == 2)
        check("live activity text", "delivered" in (cdp.js("document.getElementById('liveActivity').textContent") or ""))
        time.sleep(2.2)
        check("stats count-up ran", cdp.js("document.querySelector('[data-count=\"1248\"]').textContent") == "1,248")
        check("hero visual rendered", cdp.js("document.querySelectorAll('.absolute.rounded-full').length >= 2"))
        check("no horizontal overflow", cdp.js("document.documentElement.scrollWidth <= window.innerWidth + 1"),
              str(cdp.js("document.documentElement.scrollWidth")))
        cdp.screenshot("01-index.png")

        # ---------------------------------------------------------- service
        print("\n[service.html]")
        cdp.navigate(file_url("service.html", "?platform=instagram&service=views"))
        check("8 packages", cdp.js("document.querySelectorAll('#packages [data-qty]').length") == 8)
        price_real = cdp.js("document.getElementById('totalPrice').textContent")
        check("default total > 0", price_real != "$0.00", price_real)
        cdp.js("document.querySelector('[data-tier=\"premium\"]').click()")
        time.sleep(0.4)
        price_premium = cdp.js("document.getElementById('totalPrice').textContent")
        check("premium changes price", price_premium != price_real, f"{price_real} -> {price_premium}")
        cdp.js("document.querySelector('[data-qty=\"10000\"]').click()")
        time.sleep(0.4)
        check("best seller tile selects", cdp.js("document.querySelector('[data-qty=\"10000\"]').className.includes('border-blue-600')"))
        cdp.screenshot("02-service.png")
        cdp.js("document.getElementById('buyNow').click()")
        time.sleep(0.3)
        check("buy without link shows error", cdp.js("!document.getElementById('linkError').classList.contains('hidden')"))

        # ------------------------------------------------------------- auth
        print("\n[auth.html]")
        cdp.navigate(file_url("auth.html", "?mode=signup"))
        check("signup form visible", cdp.js("!document.getElementById('signupForm').classList.contains('hidden')"))
        cdp.screenshot("03-auth-signup.png")
        cdp.js("document.getElementById('signupForm').requestSubmit()")
        time.sleep(0.3)
        check("inline validation shows", cdp.js("!document.querySelector('[data-error=\"username\"]').classList.contains('hidden')"))
        cdp.js("document.querySelector('[data-mode=\"login\"]').click()")
        time.sleep(0.3)
        check("toggle switches to login", cdp.js("!document.getElementById('loginForm').classList.contains('hidden')"))

        # ---------------------------------------------------- dashboard seed
        print("\n[dashboard.html]")
        seed = """
        try {
          localStorage.setItem('smm.users', JSON.stringify([{username:'demo',email:'demo@example.com',password:'demo1234',balance:4.35,createdAt:Date.now()}]));
          localStorage.setItem('smm.session', JSON.stringify({username:'demo',at:Date.now()}));
        } catch (e) {}
        """
        cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": seed})
        cdp.navigate(file_url("dashboard.html", "#orders"))
        check("session accepted (no redirect)", cdp.js("location.pathname.endsWith('dashboard.html')"), cdp.js("location.href"))
        check("balance painted", cdp.js("document.getElementById('balanceDisplay').textContent") == "$4.35")
        check("6 seed orders", cdp.js("document.querySelectorAll('#ordersTableHost tbody tr').length") == 6)
        check("8 status tabs", cdp.js("document.querySelectorAll('[data-order-tab]').length") == 8)
        check("orders nav active", cdp.js("document.querySelector('[data-view=\"orders\"]').className.includes('bg-blue-50')"))
        rows_before = cdp.js("document.querySelectorAll('#ordersTableHost tbody tr').length")
        cdp.screenshot("04-dashboard-orders.png")

        # ------------------------------------------------------ browse page
        cdp.js("location.hash = '#services'")
        time.sleep(0.9)
        check("categories rendered", cdp.js("document.querySelectorAll('#servicesList section').length") > 10)
        check("platform filters rendered", cdp.js("document.querySelectorAll('#platformRow [data-platform]').length") >= 15)
        cdp.js("document.querySelector('[data-platform=\"youtube\"]').click()")
        time.sleep(0.4)
        check("platform filter narrows list", cdp.js("document.querySelectorAll('#servicesList section').length") == 6)
        cdp.screenshot("05-dashboard-services.png")

        # -------------------------------------------------------- new order
        cdp.js("location.hash = '#new-order'")
        time.sleep(0.9)
        check("platform select populated", cdp.js("document.getElementById('noPlatform').options.length") > 10)
        view_text = cdp.js("document.getElementById('view').textContent") or ""
        check("summary cards rendered", all(label in view_text for label in ["Account Balance", "My Orders", "Total Spent"]))
        check("tabs rendered", cdp.js("document.querySelectorAll('[data-no-tab]').length") == 3)
        check("empty summary before selection",
              cdp.js("document.getElementById('noSummary').textContent.includes('Choose a category and service')"))
        check("place button disabled until service", cdp.js("document.getElementById('noPlaceOrder').disabled"))

        # custom category + service dropdowns
        cdp.js("document.getElementById('catButton').click()")
        time.sleep(0.3)
        check("category dropdown opens", cdp.js("!document.getElementById('catPanel').classList.contains('hidden')"))
        check("category list populated", cdp.js("document.querySelectorAll('#catList [data-pick-cat]').length") > 3)
        cdp.js("const s=document.getElementById('catSearch'); s.value='followers'; s.dispatchEvent(new Event('input',{bubbles:true}));")
        time.sleep(0.2)
        check("category search filters", cdp.js("document.querySelectorAll('#catList [data-pick-cat]').length") < 10)
        cdp.js("document.querySelector('#catList [data-pick-cat]').click()")
        time.sleep(0.3)
        check("category applied", cdp.js("document.getElementById('catButtonLabel').textContent.includes('Followers')"))
        check("service picker enabled", cdp.js("!document.getElementById('svcButton').disabled"))

        cdp.js("document.getElementById('svcButton').click()")
        time.sleep(0.3)
        check("service dropdown opens", cdp.js("!document.getElementById('svcPanel').classList.contains('hidden')"))
        check("service rows show full text", cdp.js("document.getElementById('svcList').textContent.includes('per 1000')"))
        cdp.js("document.querySelector('#svcList [data-pick-svc]').click()")
        time.sleep(0.3)
        check("service label carries badge",
              cdp.js("document.getElementById('svcButtonLabel').textContent.includes('ID ') && document.getElementById('svcButtonLabel').textContent.includes('per 1000')"))
        check("average completion box filled", cdp.js("document.getElementById('noAvgTime').textContent !== '—'"))
        check("qty placeholder lists limits", cdp.js("document.getElementById('noQty').placeholder.includes('Min:')"))
        check("qty hint blue and right aligned",
              cdp.js("getComputedStyle(document.getElementById('noQtyHint')).color === 'rgb(37, 99, 235)' && getComputedStyle(document.getElementById('noQtyHint')).textAlign === 'right'"))

        # search tab
        cdp.js("document.querySelector('[data-no-tab=\"search\"]').click()")
        time.sleep(0.3)
        check("search tab visible", cdp.js("!document.querySelector('[data-no-panel=\"search\"]').classList.contains('hidden')"))
        cdp.js("const q=document.getElementById('noSearch'); q.value='views'; q.dispatchEvent(new Event('input',{bubbles:true}));")
        time.sleep(0.3)
        check("search results rendered", cdp.js("document.querySelectorAll('#noSearchResults [data-pick-service]').length") > 5)
        cdp.js("document.querySelector('#noSearchResults [data-pick-service]').click()")
        time.sleep(0.5)
        check("search selection returns to order tab", cdp.js("!document.querySelector('[data-no-panel=\"order\"]').classList.contains('hidden')"))
        check("search selection focuses link", cdp.js("document.activeElement && document.activeElement.id === 'noLink'"))

        # Buy from Browse Services -> preselection bar, populated summary, focused link
        cdp.js("location.hash = '#services'")
        time.sleep(0.6)
        cdp.js("document.querySelector('[data-buy]').click()")
        time.sleep(0.9)
        check("preselection bar visible", cdp.js("!document.getElementById('noPreselectBar').classList.contains('hidden')"))
        check("preselection names service", cdp.js("document.getElementById('noPreselectName').textContent.length > 3"))
        check("summary shows selected service", cdp.js("document.getElementById('noSummary').textContent.includes('Service ID')"))
        check("link field focused", cdp.js("document.activeElement && document.activeElement.id === 'noLink'"))
        check("place button enabled", cdp.js("!document.getElementById('noPlaceOrder').disabled"))
        cdp.js("""
          const qty = document.getElementById('noQty');
          qty.value = qty.min;
          qty.dispatchEvent(new Event('input', {bubbles:true}));
          const link = document.getElementById('noLink');
          link.value = 'https://www.instagram.com/p/PLACEHOLDER/';
          link.dispatchEvent(new Event('input', {bubbles:true}));
        """)
        time.sleep(0.3)
        check("charge calculated", cdp.js("document.getElementById('noCharge').textContent") != "$0.00")
        cdp.screenshot("06-dashboard-new-order.png")

        balance_before = cdp.js("document.getElementById('balanceDisplay').textContent")
        cdp.js("document.getElementById('newOrderForm').requestSubmit()")
        time.sleep(1.2)
        check("order placed -> lands on orders", cdp.js("location.hash") == "#orders")
        balance_after = cdp.js("document.getElementById('balanceDisplay').textContent")
        check("balance deducted", balance_after != balance_before, f"{balance_before} -> {balance_after}")
        rows_after = cdp.js("document.querySelectorAll('#ordersTableHost tbody tr').length")
        check("order row added", rows_after == rows_before + 1, f"{rows_before} -> {rows_after}")

        # ---------------------------------------------------- bulk ordering
        cdp.js("location.hash = '#new-order'")
        time.sleep(0.8)
        check("bulk panel hidden by default", cdp.js("document.querySelector('[data-no-panel=\"bulk\"]').classList.contains('hidden')"))
        cdp.js("document.querySelector('[data-no-tab=\"bulk\"]').click()")
        time.sleep(0.3)
        check("bulk tab shows panel", cdp.js("!document.querySelector('[data-no-panel=\"bulk\"]').classList.contains('hidden')"))
        cdp.js("""
          const first = DATA.categories[0].services[0];
          const second = DATA.categories[1].services[0];
          document.getElementById('bulkInput').value = [
            first.id + ' | https://www.instagram.com/p/BULK1/ | ' + first.min,
            '999999 | not-a-link | 10',
            second.id + ' | https://www.instagram.com/p/BULK2/ | ' + second.min
          ].join('\\n');
        """)
        orders_before_bulk = cdp.js("JSON.parse(localStorage.getItem('smm.orders')||'[]').length")
        balance_before_bulk = cdp.js("document.getElementById('balanceDisplay').textContent")

        cdp.js("document.getElementById('bulkSubmit').click()")
        time.sleep(0.5)
        check("bulk shows per-line error",
              cdp.js("!document.getElementById('bulkErrors').classList.contains('hidden') && document.getElementById('bulkErrors').textContent.includes('Line 2')"))
        check("bulk created nothing on error",
              cdp.js("JSON.parse(localStorage.getItem('smm.orders')||'[]').length") == orders_before_bulk)
        check("bulk balance untouched",
              cdp.js("document.getElementById('balanceDisplay').textContent") == balance_before_bulk)

        cdp.js("""
          const input = document.getElementById('bulkInput');
          input.value = input.value.split('\\n').filter((line) => line.indexOf('999999') !== 0).join('\\n');
          input.dispatchEvent(new Event('input', {bubbles:true}));
        """)
        cdp.js("document.getElementById('bulkSubmit').click()")
        time.sleep(1.0)
        orders_after_bulk = cdp.js("JSON.parse(localStorage.getItem('smm.orders')||'[]').length")
        check("bulk placed two orders", orders_after_bulk == orders_before_bulk + 2, f"{orders_before_bulk} -> {orders_after_bulk}")
        check("bulk lands on orders", cdp.js("location.hash") == "#orders")
        toast_text = cdp.js("(document.getElementById('toastHost') || {}).textContent || ''")
        check("bulk toast states count", "2 orders placed" in (toast_text or ""), str(toast_text))

        # ------------------------------------------------------ cancel flow
        balance_pre = cdp.js("document.getElementById('balanceDisplay').textContent")
        cdp.js("document.querySelector('[data-cancel]').click()")
        time.sleep(0.5)
        check("cancel refunds balance", cdp.js("document.getElementById('balanceDisplay').textContent") != balance_pre)
        check("toast shown", cdp.js("!!document.getElementById('toastHost')"))

        # ------------------------------------------------------------ mobile
        cdp.viewport(390, 844, mobile=True)
        cdp.navigate(file_url("dashboard.html", "#orders"))
        time.sleep(0.6)
        check("mobile shows cards", cdp.js("getComputedStyle(document.getElementById('ordersTableHost')).display") == "none")
        check("mobile card count", cdp.js("document.querySelectorAll('#ordersCardsHost article').length") >= 6)
        cdp.screenshot("07-dashboard-mobile.png", width=390, mobile=True)

        cdp.navigate(file_url("index.html"))
        check("mobile hero renders", cdp.js("document.querySelector('h1').getBoundingClientRect().height") > 40)
        check("mobile has no horizontal overflow", cdp.js("document.documentElement.scrollWidth <= window.innerWidth + 1"),
              str(cdp.js("document.documentElement.scrollWidth")))
        cdp.js("document.querySelector('[data-menu-toggle]').click()")
        time.sleep(0.2)
        check("mobile menu opens", cdp.js("!document.getElementById('mobileMenu').classList.contains('hidden')"))
        cdp.screenshot("08-index-mobile.png", width=390, mobile=True, settle=2.0)

        print("\nconsole errors:", console_errors if console_errors else "none")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)

    print("\n" + ("ALL CHECKS PASSED" if not failures else f"{len(failures)} FAILURES: {failures}"))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
