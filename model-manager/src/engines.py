"""Engines: Basalt, Ollama, ComfyUI. Runners only.

The model manager starts, stops and reports them, and owns the
VRAM lock: starting one engine stops the others first.
"""
import subprocess
import threading
import time
import urllib.request

from guards import guard_never_together, protect_agent_memory


class Engines:
    def __init__(self, config):
        self.config = config
        self.definitions = config["engines"]
        self.state = {
            name: {"state": "off", "proc": None}
            for name in self.definitions
        }
        self.lock = threading.Lock()

    def is_up(self, name):
        url = self.definitions[name]["url"]
        for path in ("/v1/models", ""):
            try:
                urllib.request.urlopen(url + path, timeout=3)
                return True
            except Exception:
                continue
        return False

    def refresh(self):
        for name in self.definitions:
            if self.state[name]["state"] != "loading":
                self.state[name]["state"] = "loaded" if self.is_up(name) else "off"

    def status(self):
        self.refresh()
        return {
            name: {"state": s["state"], "url": self.definitions[name]["url"]}
            for name, s in self.state.items()
        }

    def states_only(self):
        self.refresh()
        return {name: s["state"] for name, s in self.state.items()}

    def start(self, name):
        with self.lock:
            refusal = guard_never_together(
                name, self.definitions, self.is_up, self.stop)
            if refusal:
                return {"engine": name, "state": "off", "error": refusal}

            protect_agent_memory(self.config)

            for other in self.definitions:
                if other != name:
                    self.stop(other)

            if self.is_up(name):
                self.state[name]["state"] = "loaded"
                return {"engine": name, "state": "loaded"}

            command = self.definitions[name].get("start_cmd")
            if not command:
                return {"engine": name, "state": "off",
                        "error": "no start_cmd in config"}

            self.state[name]["state"] = "loading"
            self.state[name]["proc"] = subprocess.Popen(
                command, shell=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            for _ in range(120):
                if self.is_up(name):
                    self.state[name]["state"] = "loaded"
                    return {"engine": name, "state": "loaded"}
                time.sleep(2)

            self.state[name]["state"] = "off"
            return {"engine": name, "state": "off", "error": "timeout"}

    def stop(self, name):
        # stop_cmd lets the manager stop an engine it did not start,
        # for example one running under systemd.
        command = self.definitions[name].get("stop_cmd")
        if command:
            subprocess.run(command, shell=True, timeout=60,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        proc = self.state[name].get("proc")
        proc_was_running = bool(proc and proc.poll() is None)
        if proc_was_running:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()

        self.state[name]["proc"] = None

        # Never report "off" on faith. An engine the manager did not
        # start, with no stop_cmd in config, is still running after
        # this call, and saying otherwise leaves VRAM occupied while
        # everyone believes it is free. Verify, and say so honestly.
        if self.is_up(name):
            if command or proc_was_running:
                for _ in range(10):
                    time.sleep(1)
                    if not self.is_up(name):
                        break
            if self.is_up(name):
                self.state[name]["state"] = "loaded"
                return {"engine": name, "state": "loaded",
                        "error": "still running: no working stop_cmd "
                                 "and not started by the manager"}

        if self.state[name]["state"] != "loading":
            self.state[name]["state"] = "off"
        return {"engine": name, "state": "off"}
