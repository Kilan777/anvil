"""A persistent headless Chrome that renders the model when no UI window can.

`await ensure(session)` starts one Chrome (software WebGL, no window) pointed at `<server url>/?headless=1`.
The page connects to the server's WebSocket with role "headless" and answers `shot` requests exactly like a
normal UI window does (web/js/main.js `shot()`), so Claude's renders never move the user's camera.
The browser is reused for every later render and goes away with the server.
"""
from __future__ import annotations

import asyncio
import atexit
import ctypes
import os
import shutil
import signal
import subprocess
import tempfile
import time

CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
_proc: subprocess.Popen | None = None
_dir: str | None = None
_lock: asyncio.Lock | None = None
_started = 0.0


def chrome_path() -> str | None:
    p = os.environ.get("ANVIL_CHROME")
    if p and os.path.exists(p):
        return p
    for n in CHROME_NAMES:
        p = shutil.which(n)
        if p:
            return p
    return None


def server_url() -> str:
    return os.environ.get("ANVIL_URL", f"http://127.0.0.1:{os.environ.get('ANVIL_PORT', 8150)}").rstrip("/")


def viewers(session) -> list:
    """The connected headless viewers (WebSockets that said hello with role "headless")."""
    out = []
    for ws in list(session.clients):
        if str(getattr(ws.state, "role", "")) == "headless":
            out.append(ws)
    return out


def running() -> bool:
    return _proc is not None and _proc.poll() is None


def _die_with_parent():       # the browser must never outlive the server (even when the server is killed)
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)      # PR_SET_PDEATHSIG
    except Exception:  # noqa: BLE001
        pass


def _start(width=1280, height=860):
    global _proc, _dir, _started
    exe = chrome_path()
    if not exe:
        raise RuntimeError("no Chrome / Chromium found for headless renders (install one or set ANVIL_CHROME)")
    _dir = tempfile.mkdtemp(prefix="anvil-headless-")
    args = [exe, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",
            f"--user-data-dir={_dir}", "--no-first-run", "--no-default-browser-check", f"--window-size={width},{height}",
            "--hide-scrollbars", "--mute-audio", "--remote-debugging-port=0", "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--disable-extensions",
            "--disable-component-update", "--disable-features=Translate,MediaRouter",
            f"{server_url()}/?headless=1"]
    _proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_die_with_parent)
    _started = time.time()


def shutdown():
    """Stop the headless browser (also runs when the server exits)."""
    global _proc, _dir
    p, d = _proc, _dir
    _proc = _dir = None
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=3)
        except Exception:  # noqa: BLE001
            p.kill()
    if d:
        shutil.rmtree(d, ignore_errors=True)


atexit.register(shutdown)


async def ensure(session, timeout: float = 40.0):
    """Make sure a headless viewer is connected, starting Chrome when needed.  Returns its WebSocket."""
    global _lock
    v = viewers(session)
    if v:
        return v[0]
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        v = viewers(session)
        if v:
            return v[0]
        if running() and time.time() - _started > 20:
            shutdown()                      # it is up but lost its connection and did not come back: start over
        if not running():
            _start()
        t0 = time.time()
        while time.time() - t0 < timeout:
            v = viewers(session)
            if v:
                await asyncio.sleep(0.4)    # let the page finish its first state load
                return v[0]
            if not running():
                raise RuntimeError("headless Chrome exited while starting")
            await asyncio.sleep(0.1)
        raise RuntimeError("headless Chrome started but its page never connected to the server")
