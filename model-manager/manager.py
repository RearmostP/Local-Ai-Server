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


NEVER_TOGETHER = [("basalt", "ollama")]


def guard_never_together(name):
    """Hard rule: Basalt and Ollama never run in parallel. Ever.
    There is no need for it, and it prevents problems we have not
    thought of. Refuse to start if the other is up and cannot stop."""
    for a, b in NEVER_TOGETHER:
        other = b if name == a else a if name == b else None
        if other and engine_up(other):
            stop_engine(other)
            for _ in range(30):
                if not engine_up(other):
                    break
                time.sleep(1)
            if engine_up(other):
                return f"refused: {other} still up, {name} and {other} never run together"
    return None


def memory_scan():
    """What is in memory right now: VRAM per process and system RAM."""
    out = {"vram": None, "ram": None}
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10)
        out["vram"] = [line.strip() for line in r.stdout.splitlines() if line.strip()]
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10)
        out["vram_total"] = r.stdout.strip()
    except Exception as e:
        out["vram_error"] = str(e)
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            info = dict(line.split(":", 1) for line in f if ":" in line)
        out["ram"] = {k.strip(): info[k].strip()
                      for k in ("MemTotal", "MemAvailable") if k in info}
    except Exception as e:
        out["ram_error"] = str(e)
    refresh()
    out["engines"] = {name: s["state"] for name, s in state.items()}
    return out


def protect_agent_memory():
    """Before an aggressive unload, ask agents to checkpoint memory.
    Best effort: if the agents service is down, log and continue."""
    url = CONFIG.get("agents_url")
    if not url:
        return {"checkpoint": "no agents_url in config"}
    try:
        req = urllib.request.Request(url + "/checkpoint", data=b"{}",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return {"checkpoint": resp.status}
    except Exception as e:
        return {"checkpoint": f"failed: {e}"}


def start_engine(name):
    """Start one engine, stopping the others first (VRAM lock)."""
    with lock:
        refusal = guard_never_together(name)
        if refusal:
            return {"engine": name, "state": "off", "error": refusal}
        protect_agent_memory()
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
    cmd = ENGINES[name].get("stop_cmd")
    if cmd:
        subprocess.run(cmd, shell=True, timeout=60,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        elif self.path == "/memory":
            self.send_json(memory_scan())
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
