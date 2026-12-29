#!/usr/bin/env python3
"""Model manager: one place that owns engines and models.

Engines (Basalt, Ollama, ComfyUI) are runners only. This service starts,
stops and reports them, owns VRAM locking, and gives agents a brain
without them knowing which engine runs behind it.

All paths and ports come from config.json next to this file.
"""
import json
import os
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
    CONFIG = json.load(f)

ENGINES = CONFIG["engines"]
state = {name: {"state": "off", "proc": None} for name in ENGINES}
lock = threading.Lock()


def engine_up(name):
    url = ENGINES[name]["url"]
    try:
        urllib.request.urlopen(url + "/v1/models", timeout=3)
        return True
    except Exception:
        try:
            urllib.request.urlopen(url, timeout=3)
            return True
        except Exception:
            return False


def refresh():
    for name in ENGINES:
        if state[name]["state"] != "loading":
            state[name]["state"] = "loaded" if engine_up(name) else "off"


def start_engine(name):
    """Start one engine, stopping the others first (VRAM lock)."""
    with lock:
        for other in ENGINES:
            if other != name:
                stop_engine(other)
        if engine_up(name):
            state[name]["state"] = "loaded"
            return {"engine": name, "state": "loaded"}
        cmd = ENGINES[name].get("start_cmd")
        if not cmd:
            return {"engine": name, "state": "off",
                    "error": "no start_cmd in config"}
        state[name]["state"] = "loading"
        state[name]["proc"] = subprocess.Popen(
            cmd, shell=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            if engine_up(name):
                state[name]["state"] = "loaded"
                return {"engine": name, "state": "loaded"}
            time.sleep(2)
        state[name]["state"] = "off"
        return {"engine": name, "state": "off", "error": "timeout"}


def stop_engine(name):
    proc = state[name].get("proc")
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    state[name]["proc"] = None
    if state[name]["state"] != "loading":
        state[name]["state"] = "off"
    return {"engine": name, "state": "off"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/status":
            refresh()
            self.send_json({name: {"state": s["state"],
                                   "url": ENGINES[name]["url"]}
                            for name, s in state.items()})
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            req = {}
        engine = req.get("engine")
        if engine not in ENGINES:
            self.send_json({"error": "unknown engine"}, 400)
            return
        if self.path == "/start":
            self.send_json(start_engine(engine))
        elif self.path == "/stop":
            with lock:
                self.send_json(stop_engine(engine))
        else:
            self.send_json({"error": "not found"}, 404)


if __name__ == "__main__":
    port = CONFIG.get("port", 18110)
    print(f"model-manager on {port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
