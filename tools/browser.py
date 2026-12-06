"""Tiny Chrome DevTools client for testing the Anvil UI headlessly (no extra dependencies).

    from tools.browser import Browser
    b = Browser(); b.goto("http://127.0.0.1:8150/"); b.wait("window.app && app.state")
    b.shot("/tmp/x.png"); b.click(400, 300); print(b.js("app.state.bodies.length")); b.close()
"""
from __future__ import annotations

import atexit
import base64
import ctypes
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request

from websockets.sync.client import connect


def _die_with_parent():
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)      # PR_SET_PDEATHSIG
    except Exception:  # noqa: BLE001
        pass


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Browser:
    def __init__(self, width=1500, height=950, headless=True, gpu=False, scale=1):
        self.port = _free_port()
        self.dir = tempfile.mkdtemp(prefix="anvil-chrome-")
        exe = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        args = [exe, f"--remote-debugging-port={self.port}", f"--user-data-dir={self.dir}", "--no-first-run", "--no-default-browser-check",
                f"--window-size={width},{height}", "--hide-scrollbars", "--mute-audio", "--remote-allow-origins=*",
                "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"]
        if headless:
            args += ["--headless=new"]
        if not gpu:
            args += ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
        args.append("about:blank")
        # the browser must never outlive the script that started it (a crashed test would otherwise leave a
        # software-rendering Chrome burning CPU forever)
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_die_with_parent)
        atexit.register(self.close)
        self.id = 0
        self.logs = []
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json"))
                page = next(t for t in tabs if t["type"] == "page")
                self.ws = connect(page["webSocketDebuggerUrl"], max_size=None)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.1)
        else:
            raise RuntimeError("Chrome did not start")
        self._urls = {}
        self.events = []
        self.t0 = time.time()
        self.cmd("Page.enable")
        self.cmd("Runtime.enable")
        self.cmd("Network.enable")
        self.cmd("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=scale, mobile=False)   # scale=2: a HiDPI screen

    def cmd(self, method, **params):
        self.id += 1
        mid = self.id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv(timeout=60))
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})
            if m.get("method") == "Runtime.consoleAPICalled":
                self.logs.append(m["params"]["type"] + ": " + " ".join(str(a.get("value", a.get("description", ""))) for a in m["params"]["args"]))
            elif m.get("method") in ("Page.frameNavigated", "Inspector.targetCrashed", "Page.frameStartedLoading"):
                self.events.append((round(time.time() - self.t0, 2), m["method"], (m["params"].get("frame") or {}).get("url", "")))
            elif m.get("method") == "Network.requestWillBeSent":
                self._urls[m["params"]["requestId"]] = m["params"]["request"]["url"]
            elif m.get("method") == "Network.loadingFailed":
                self.logs.append(f"NETWORK FAIL: {self._urls.get(m['params']['requestId'], '?')} {m['params'].get('errorText')} canceled={m['params'].get('canceled')}")
                self.events.append((round(time.time() - self.t0, 2), "FAIL", self._urls.get(m["params"]["requestId"], "?")))
            elif m.get("method") == "Runtime.exceptionThrown":
                d = m["params"]["exceptionDetails"]
                self.logs.append("EXCEPTION: " + str(d.get("exception", {}).get("description", d.get("text"))))

    def goto(self, url):
        self.cmd("Page.navigate", url=url)
        time.sleep(0.3)

    def js(self, expr, await_promise=True):
        r = self.cmd("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=await_promise)
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise RuntimeError("JS: " + str(d.get("exception", {}).get("description", d.get("text"))))
        return r.get("result", {}).get("value")

    def wait(self, expr, timeout=20.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if self.js(expr):
                    return True
            except RuntimeError:
                pass
            time.sleep(0.1)
        raise TimeoutError(f"wait: {expr}\nlogs: {self.logs[-10:]}")

    def shot(self, path, clip=None):
        params = {"format": "png"}
        if clip:
            params["clip"] = {"x": clip[0], "y": clip[1], "width": clip[2], "height": clip[3], "scale": 1}
        r = self.cmd("Page.captureScreenshot", **params)
        with open(path, "wb") as f:
            f.write(base64.b64decode(r["data"]))
        return path

    # ---- input
    def mouse(self, kind, x, y, button="left", buttons=None, clicks=1, modifiers=0):
        b = {"left": 1, "right": 2, "middle": 4, "none": 0}[button]
        self.cmd("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, buttons=b if buttons is None else buttons,
                 clickCount=clicks, modifiers=modifiers)

    def move(self, x, y):
        self.mouse("mouseMoved", x, y, button="none", buttons=0)

    def click(self, x, y, button="left", modifiers=0, double=False):
        self.move(x, y)
        self.mouse("mousePressed", x, y, button, clicks=1, modifiers=modifiers)
        self.mouse("mouseReleased", x, y, button, clicks=1, modifiers=modifiers)
        if double:
            self.mouse("mousePressed", x, y, button, clicks=2, modifiers=modifiers)
            self.mouse("mouseReleased", x, y, button, clicks=2, modifiers=modifiers)

    def drag(self, x0, y0, x1, y1, button="left", steps=8, modifiers=0):
        self.move(x0, y0)
        self.mouse("mousePressed", x0, y0, button, modifiers=modifiers)
        for i in range(1, steps + 1):
            self.mouse("mouseMoved", x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps, button, modifiers=modifiers)
        self.mouse("mouseReleased", x1, y1, button, modifiers=modifiers)

    def wheel(self, x, y, dy):
        self.cmd("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=dy)

    def key(self, key, modifiers=0, text=None):
        codes = {"Enter": 13, "Escape": 27, "Tab": 9, "Backspace": 8, "Delete": 46, "ArrowUp": 38, "ArrowDown": 40}
        p = {"key": key, "modifiers": modifiers}
        if key in codes:
            p["windowsVirtualKeyCode"] = codes[key]
            p["code"] = key
            if key == "Enter":
                p["text"] = "\r"
        elif len(key) == 1:
            p["text"] = text if text is not None else key
            p["windowsVirtualKeyCode"] = ord(key.upper())
            p["code"] = ("Key" + key.upper()) if key.isalpha() else ("Digit" + key if key.isdigit() else "")
        self.cmd("Input.dispatchKeyEvent", type="keyDown", **p)
        self.cmd("Input.dispatchKeyEvent", type="keyUp", **{k: v for k, v in p.items() if k != "text"})

    def type(self, text):
        self.cmd("Input.insertText", text=text)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if getattr(self, "_closed", False):
            return
        self._closed = True
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        shutil.rmtree(self.dir, ignore_errors=True)
