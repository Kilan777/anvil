import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request


def _alive(url):
    try:
        with urllib.request.urlopen(url + "/api/describe?detail=brief", timeout=1.5) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _open_window(url):
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    cmds = ([[chrome, f"--app={url}", "--new-window", "--class=anvil"]] if chrome else []) + [["xdg-open", url]]
    for cmd in cmds:
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except OSError:
            continue


def main():
    ap = argparse.ArgumentParser(prog="anvil", description="Anvil: local parametric CAD with simulation and Claude built in")
    ap.add_argument("file", nargs="?", help=".anvil document to open (created if it does not exist)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("ANVIL_PORT", 8150)))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true", help="run the server only")
    a = ap.parse_args()
    url = f"http://{a.host}:{a.port}"
    path = os.path.abspath(os.path.expanduser(a.file)) if a.file else None

    if _alive(url):
        # already running: just bring up a window (and open the file there)
        if path and os.path.exists(path):
            req = urllib.request.Request(url + "/api/file", json.dumps({"action": "open", "path": path}).encode(), {"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=30)
        if not a.no_browser:
            _open_window(url + "/")
        else:
            print(f"Anvil is already running at {url}")
        return

    import uvicorn
    from . import server
    s = server.S()
    if path:
        if os.path.exists(path):
            s.open(path)
        else:
            s.new(os.path.splitext(os.path.basename(path))[0])
            s.doc.save(path)
    else:
        # pick up where you left off: the most recently changed document
        from .document import DOCS_DIR
        try:
            docs = [os.path.join(DOCS_DIR, f) for f in os.listdir(DOCS_DIR) if f.endswith(".anvil")]
            if docs:
                s.open(max(docs, key=os.path.getmtime))
        except OSError:
            pass
    os.environ["ANVIL_URL"] = url
    if not a.no_browser:
        def launch():
            for _ in range(100):
                if _alive(url):
                    break
                time.sleep(0.1)
            _open_window(url + "/")
        threading.Thread(target=launch, daemon=True).start()
    print(f"Anvil running at {url}  (Ctrl+C to stop)")
    # open windows keep a WebSocket to the server: do not wait for them when asked to stop
    uvicorn.run(server.app, host=a.host, port=a.port, log_level="warning", timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
