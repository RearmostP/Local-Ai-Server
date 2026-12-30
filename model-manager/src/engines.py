"""Engines: Basalt, Ollama, ComfyUI. Runners only.

The model manager starts, stops and reports them, and owns the
VRAM lock: Basalt and Ollama never run together; starting one
stops the other first. ComfyUI is disabled in config for now:
start refuses it, status reports "disabled" (with up=true if a
stray process still answers), and stop still works through its
stop_cmd once one is defined. When it returns, its start_cmd must
listen on 127.0.0.1 only; a 0.0.0.0 bind is refused here. A newer start
request supersedes a loading one instead of queueing behind it:
clicking Basalt while Ollama is still loading stops Ollama and
loads Basalt.

State is truthful: "loaded" means a model is actually resident,
not merely that a wrapper process answers on its port. Basalt's
wrapper can stay up after its model was unloaded, and Ollama
serve runs happily with no model in VRAM; both used to report
"loaded" and the settings screen showed a model that was not
there. Each engine is probed for its resident model and its
available models, and the last known available list is cached
so it does not vanish when the engine is stopped.

Engines are internal only: every path that would report "loaded"
first verifies from the socket itself (/proc/net/tcp{,6}) that
the engine listens on loopback only, and refresh/status report
"local_only" and stop an exposed engine that appeared outside
the manager. Errors returned to clients are generic; details
(URLs, paths, raw exceptions) go to the private server log.
"""
import glob
import ipaddress
import re
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from guards import guard_never_together, protect_agent_memory


def _log_error(context, error):
    """Private detail for the server log; clients get generics."""
    print(f"model-manager: {context}: {error!r}",
          file=sys.stderr, flush=True)


def _get_json(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except Exception:
        return None


def _post_json(url, payload, timeout=30):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


# Wildcard binds in a start_cmd, in the spellings engines accept:
# --host 0.0.0.0, --host ::, --listen [::], --host 0, --host *
_WILDCARD_BIND = re.compile(
    r"(?:--host|--listen|--bind|--address)[= ]+"
    r"\[?(?:0\.0\.0\.0|::|0|\*)\]?(?=[\s'\"]|$)")


def _binds_wildcard(command):
    return bool(command and _WILDCARD_BIND.search(command))


def _proc_address_is_loopback(hex_addr):
    """Decode a /proc/net/tcp{,6} local address, True if loopback.

    Addresses are hex with each 4-byte word little-endian:
    0100007F is 127.0.0.1. IPv6 loopback ::1 and IPv4-mapped
    loopback ::ffff:127.0.0.1 (dual-stack sockets) both count;
    anything unparseable is treated as not loopback (fail closed).
    """
    try:
        raw = bytes.fromhex(hex_addr)
    except ValueError:
        return False
    if len(raw) == 4:
        address = ipaddress.IPv4Address(raw[::-1])
        return address.is_loopback  # 127.0.0.0/8
    if len(raw) == 16:
        words = [raw[i:i + 4][::-1] for i in range(0, 16, 4)]
        address = ipaddress.IPv6Address(b"".join(words))
        if address.is_loopback:  # ::1
            return True
        mapped = address.ipv4_mapped
        return bool(mapped and mapped.is_loopback)
    return False


def _listener_is_local(port, proc_paths=("/proc/net/tcp",
                                          "/proc/net/tcp6")):
    """True/False/None: is anything listening on port, and local?

    Reads /proc/net/tcp{,6} instead of trusting the command line:
    the guard that matters is what actually bound. False if any
    listener on the port is non-loopback, even beside a loopback
    one. None means could not tell (no procfs / no listener seen),
    caller decides.
    """
    seen = False
    for path in proc_paths:
        try:
            with open(path, encoding="utf-8") as proc_file:
                lines = proc_file.read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 4 or parts[3] != "0A":  # LISTEN
                continue
            addr, _, hexport = parts[1].rpartition(":")
            try:
                if int(hexport, 16) != port:
                    continue
            except ValueError:
                continue
            seen = True
            if not _proc_address_is_loopback(addr):
                return False
    return True if seen else None


class Engines:
    def __init__(self, config):
        self.config = config
        self.definitions = config["engines"]
        self.state = {
            name: {"state": "off", "proc": None, "up": False,
                   "model": None, "models": [], "local_only": None}
            for name in self.definitions
        }
        self.lock = threading.Lock()  # one start operation at a time
        self.state_lock = threading.Lock()  # generation / active only
        self.generation = 0
        # (engine, generation) of the newest start operation. The
        # generation matters: a second start for the same engine
        # must not be cleared by the first one finishing.
        self.active_operation = None
        # Exposed-engine enforcement from refresh(): one stop thread
        # per engine, with a cooldown so a stop that fails does not
        # turn every status poll into another stop attempt.
        self._enforcing = set()
        self._enforce_lock = threading.Lock()
        self._last_enforce = {}

    # Per-engine liveness probe. A single generic path is wrong:
    # Ollama answers 404 on /v1/models and /, so probing those made
    # a running Ollama invisible to the never-together guard and to
    # stop verification.
    _UP_PATHS = {
        "basalt": "/v1/models",
        "ollama": "/api/tags",
        "comfyui": "/",
    }

    def is_up(self, name):
        url = self.definitions[name]["url"].rstrip("/")
        path = self._UP_PATHS.get(name, "/v1/models")
        try:
            with urllib.request.urlopen(url + path, timeout=3):
                return True
        except urllib.error.HTTPError:
            # Something HTTP answered on the engine port. Even a
            # 404 means "up" for guard/stop purposes: fail safe and
            # treat it as running rather than starting a second
            # engine beside it.
            return True
        except Exception:
            return False

    def _local_only(self, name):
        """True/False/None from the listening socket of `name`."""
        port = urlparse(self.definitions[name]["url"]).port
        if not port:
            return None
        return _listener_is_local(port)

    def _probe_basalt(self):
        """Resident model from /v1/models status, not just port open."""
        url = self.definitions["basalt"]["url"].rstrip("/")
        data = _get_json(url + "/v1/models")
        if data is None:
            # Wrapper down: available models are the weight files.
            weights = self.definitions["basalt"].get("weights_dir", "")
            models = [os.path.basename(p)[:-len(".basalt")]
                      for p in sorted(glob.glob(
                          os.path.join(weights, "*.basalt")))]
            return False, None, models
        models, resident = [], None
        for item in data.get("data", []):
            models.append(item.get("id"))
            status = (item.get("status") or {}).get("value")
            if status == "loaded" and not item.get("asleep"):
                resident = item.get("id")
        return True, resident, [m for m in models if m]

    def _probe_ollama(self):
        """Resident model from /api/ps, available from /api/tags."""
        url = self.definitions["ollama"]["url"].rstrip("/")
        tags = _get_json(url + "/api/tags")
        if tags is None:
            return False, None, []
        models = [m.get("name") for m in tags.get("models", [])]
        ps = _get_json(url + "/api/ps") or {}
        running = [m.get("name") for m in ps.get("models", [])]
        return True, (running[0] if running else None), \
            [m for m in models if m]

    def probe(self, name):
        """Return (up, resident_model, available_models)."""
        if name == "basalt":
            return self._probe_basalt()
        if name == "ollama":
            return self._probe_ollama()
        # ComfyUI has no resident-model notion here; up is loaded.
        return self.is_up(name), None, []

    def _enforce_local_only(self, name):
        """Stop an exposed engine in the background, at most once
        per cooldown. Status polls must not hang on a stop, and a
        stop that fails must not be retried on every poll."""
        now = time.monotonic()
        with self._enforce_lock:
            if name in self._enforcing:
                return
            if now - self._last_enforce.get(name, 0) < 60:
                return
            self._enforcing.add(name)
            self._last_enforce[name] = now
        _log_error(f"{name} bound a non-local address; stopping it",
                   "listener check failed")

        def stop_exposed():
            try:
                self._stop_engine(name)
            except Exception as error:
                _log_error(f"stopping exposed {name} failed", error)
            finally:
                with self._enforce_lock:
                    self._enforcing.discard(name)

        threading.Thread(target=stop_exposed, daemon=True,
                         name=f"enforce-local-{name}").start()

    def refresh(self):
        for name in self.definitions:
            entry = self.state[name]
            # Poll the wrapper: a dead child that nobody waited on
            # stays a zombie until the next stop. poll() reaps it.
            proc = entry.get("proc")
            if proc is not None and proc.poll() is not None:
                entry["proc"] = None
            up, resident, models = self.probe(name)
            entry["up"] = up
            entry["model"] = resident
            if models:
                entry["models"] = models
            # Socket truth on every refresh, not only after a start
            # we performed: an engine started outside the manager
            # (systemd Ollama with a wildcard host, a stray ComfyUI)
            # must not sit exposed while status says loaded/off.
            entry["local_only"] = self._local_only(name) if up else None
            with self.state_lock:
                active = self.active_operation
                generation = self.generation
            if entry["local_only"] is False and (
                    active is None or active[0] != name):
                # A start operation for this engine checks the
                # socket itself before reporting loaded and stops
                # it synchronously; do not race it from here.
                self._enforce_local_only(name)
            if self.definitions[name].get("disabled"):
                # Disabled in config (ComfyUI for now). Never claim
                # "off" while something answers on its port, and
                # never claim it is startable: state says disabled,
                # up says whether a stray process is really there.
                entry["state"] = "disabled"
                continue
            if entry["state"] == "loading" and (
                    active is None or active[0] != name
                    or active[1] != generation):
                # Stale loading with no current operation behind it.
                entry["state"] = "off"
            if entry["state"] != "loading":
                if name == "comfyui":
                    entry["state"] = "loaded" if up else "off"
                else:
                    entry["state"] = "loaded" if resident else "off"

    def status(self):
        self.refresh()
        return {
            name: {"state": s["state"], "up": s["up"],
                   "model": s["model"], "models": s["models"],
                   "local_only": s.get("local_only"),
                   "disabled": bool(
                       self.definitions[name].get("disabled")),
                   "url": self.definitions[name]["url"]}
            for name, s in self.state.items()
        }

    def states_only(self):
        self.refresh()
        return {name: s["state"] for name, s in self.state.items()}

    def _load_ollama_model(self, model, generation=None,
                           timeout=600, poll_seconds=0.5):
        """Ask Ollama to load a model into VRAM and keep it there.

        The generate call runs in a worker thread and this waits
        with a short poll, so a newer click (or stop) supersedes
        the wait within poll_seconds instead of being blocked
        behind the operation lock for the whole load (up to 600s).
        Returns True when loaded, False when superseded; raises
        the load error otherwise. A superseded worker may still
        finish server-side, but the superseding start stops Ollama
        through the never-together guard before loading its own
        engine, so the two never sit in VRAM together.
        """
        url = self.definitions["ollama"]["url"].rstrip("/")
        outcome = {}

        def load():
            try:
                _post_json(url + "/api/generate",
                           {"model": model, "keep_alive": -1},
                           timeout=timeout)
                outcome["loaded"] = True
            except Exception as error:  # re-raised in the waiter
                outcome["error"] = error

        worker = threading.Thread(target=load, daemon=True,
                                  name="ollama-load")
        worker.start()
        deadline = time.monotonic() + timeout
        while True:
            worker.join(poll_seconds)
            if not worker.is_alive():
                if "error" in outcome:
                    raise outcome["error"]
                return True
            if generation is not None and self._superseded(generation):
                return False
            if time.monotonic() >= deadline:
                raise TimeoutError("ollama load timed out")

    def _superseded(self, generation):
        return generation != self.generation

    def start(self, name, model=None):
        # Newest click wins. Bump the generation; the loading
        # operation notices within its short poll (Ollama load) or
        # its probe loop (wrapper start) and releases the lock.
        # No synchronous stop of the previous engine here: that
        # blocked the new click behind a stop, and the guard in
        # _start_locked stops the partner before loading anyway.
        with self.state_lock:
            self.generation += 1
            generation = self.generation
            self.active_operation = (name, generation)
        with self.lock:
            if self._superseded(generation):
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
            try:
                return self._start_locked(name, model, generation)
            finally:
                with self.state_lock:
                    # Only the operation that owns the slot clears
                    # it; an older same-engine start finishing must
                    # not clear the newer one's claim.
                    if self.active_operation == (name, generation):
                        self.active_operation = None
                    current = generation == self.generation
                if current and self.state[name]["state"] == "loading":
                    self.state[name]["state"] = "off"

    def _configured_model(self, name):
        """The fixed model an engine's start_cmd loads, if known.

        Basalt's start_cmd names one weights file; that, or the
        resident model, is the only model a start request may ask
        for. Anything else used to be silently ignored while a
        different model loaded.
        """
        definition = self.definitions[name]
        if definition.get("model"):
            return definition["model"]
        command = definition.get("start_cmd") or ""
        match = re.search(
            r"--model[= ]+['\"]?([^'\"\s]+)['\"]?", command)
        if not match:
            return None
        base = os.path.basename(match.group(1))
        return base[:-len(".basalt")] if base.endswith(".basalt") \
            else base

    def _validate_model(self, name, model, up, resident, models):
        """Error dict for an unsupported model request, else None.

        Runs before the never-together guard, so a bad request
        never stops the currently loaded engine first.
        """
        if not model:
            return None
        # Truthful state in the refusal: a resident model stays
        # loaded, the bad request changed nothing.
        state = "loaded" if resident else "off"
        if name == "ollama":
            # Only validate against a live list; when Ollama is
            # down the start loop validates once it answers.
            if up and model not in models:
                return {"engine": name, "state": state,
                        "error": "model not available in Ollama"}
            return None
        if name == "basalt":
            supported = {self._configured_model(name), resident}
            if model in supported:
                return None
            return {"engine": name, "state": state,
                    "error": "unsupported model for basalt: its "
                             "start_cmd loads a fixed model"}
        return {"engine": name, "state": state,
                "error": f"unsupported model for {name}"}

    def _refuse_if_exposed(self, name):
        """Error dict (after stopping) if the engine is exposed.

        Trust the socket, not the command line: if the engine
        bound a non-local address anyway, stop it and say so
        instead of reporting it loaded. Every path that returns
        "loaded" goes through here.
        """
        if self._local_only(name) is not False:
            return None
        _log_error(f"{name} bound a non-local address; stopping it",
                   "listener check failed")
        self._stop_engine(name)
        self.state[name]["state"] = "off"
        return {"engine": name, "state": "off",
                "error": f"{name} bound a non-local address; "
                         "stopped. Engines must listen on "
                         "127.0.0.1 only"}

    def _start_locked(self, name, model, generation):
        if self.definitions[name].get("disabled"):
            return {"engine": name, "state": "disabled",
                    "error": f"{name} is disabled in config"}
        up, resident, models = self.probe(name)
        invalid = self._validate_model(name, model, up, resident,
                                       models)
        if invalid:
            return invalid
        refusal = guard_never_together(
            name, self.definitions, self.is_up, self._stop_engine)
        if refusal:
            return {"engine": name, "state": "off", "error": refusal}
        if self._superseded(generation):
            return {"engine": name, "state": "off",
                    "error": "superseded by a newer request"}

        # No checkpoint here: stopping an engine checkpoints first
        # (see _stop_engine), which covers the guard stopping the
        # partner and a wrapper restart below. A start that stops
        # nothing unloads nothing.
        up, resident, models = self.probe(name)
        if resident and (not model or model == resident):
            exposed = self._refuse_if_exposed(name)
            if exposed:
                return exposed
            self.refresh()
            return {"engine": name, "state": "loaded",
                    "model": resident}

        if name == "ollama" and up:
            # Serve is up but nothing resident (or a different model
            # is): load the model. Only a model Ollama actually
            # lists; never let /api/generate silently pull one.
            target = model or (models[0] if models else None)
            if not target or target not in models:
                return {"engine": name, "state": "off",
                        "error": "model not available in Ollama"}
            # An already-up Ollama started outside the manager with
            # a wildcard host must be stopped, not loaded into.
            exposed = self._refuse_if_exposed(name)
            if exposed:
                return exposed
            self.state[name]["state"] = "loading"
            try:
                loaded = self._load_ollama_model(target, generation)
            except Exception as error:
                self.state[name]["state"] = "off"
                if self._superseded(generation):
                    return {"engine": name, "state": "off",
                            "error": "superseded by a newer request"}
                _log_error("ollama load failed", error)
                return {"engine": name, "state": "off",
                        "error": "ollama load failed"}
            if not loaded:
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
            exposed = self._refuse_if_exposed(name)
            if exposed:
                return exposed
            self.state[name]["state"] = "off"
            self.refresh()
            return {"engine": name,
                    "state": self.state[name]["state"],
                    "model": self.state[name]["model"]}

        if up and name == "basalt":
            # Wrapper up, model not resident: restart it clean
            # so the model actually loads.
            self._stop_engine(name)

        command = self.definitions[name].get("start_cmd")
        if not command:
            return {"engine": name, "state": "off",
                    "error": "no start_cmd in config"}
        if _binds_wildcard(command):
            # Engines are internal only; the agents reach them on
            # 127.0.0.1. A start_cmd binding every interface, in
            # any spelling (0.0.0.0, ::, [::], 0, *), is refused.
            # The listener itself is also verified after start.
            return {"engine": name, "state": "off",
                    "error": "start_cmd binds a wildcard address; "
                             "engines must listen on 127.0.0.1 only"}

        self.state[name]["state"] = "loading"
        # Keep start output: a wrapper that dies on a missing
        # library must say so, not load forever in silence.
        log_path = self.definitions[name].get(
            "start_log", f"/tmp/model-manager-{name}.log")
        try:
            log_file = open(log_path, "wb")  # rotate per start, no growth
            try:
                self.state[name]["proc"] = subprocess.Popen(
                    command, shell=True,
                    stdout=log_file, stderr=subprocess.STDOUT)
            finally:
                log_file.close()
            if self._superseded(generation):
                # Stop landed between decision and Popen: do not
                # leave a wrapper running behind a stop request.
                self._stop_engine(name)
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
        except Exception as error:
            self.state[name]["state"] = "off"
            _log_error(f"could not run {name} start_cmd", error)
            return {"engine": name, "state": "off",
                    "error": "could not run start_cmd"}
        exited_clean_polls = 0

        for _ in range(180):
            if self._superseded(generation):
                self._stop_engine(name)
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
            up, resident, models = self.probe(name)
            proc = self.state[name].get("proc")
            returncode = proc.poll() if proc is not None else None
            if returncode is not None and not resident:
                if returncode != 0:
                    # start_cmd itself failed: a dead Basalt wrapper,
                    # or systemctl refusing (no sudoers entry, unit
                    # masked). Say so now instead of timing out.
                    self.state[name]["state"] = "off"
                    _log_error(
                        f"{name} start_cmd exited with code "
                        f"{returncode} during load",
                        f"see start log {log_path}")
                    return {"engine": name, "state": "off",
                            "error": f"{name} start_cmd exited with "
                                     f"code {returncode} during load"}
                if name != "ollama" and not up:
                    # A direct wrapper exiting cleanly before it
                    # answers is still a failed start.
                    self.state[name]["state"] = "off"
                    _log_error(f"{name} exited during load",
                               f"see start log {log_path}")
                    return {"engine": name, "state": "off",
                            "error": f"{name} exited during load"}
                if name == "ollama" and not up:
                    # systemctl start exited 0 but serve never came
                    # up (unit died right after). Give it a short
                    # grace, then report instead of 6 minutes.
                    exited_clean_polls += 1
                    if exited_clean_polls >= 5:
                        self.state[name]["state"] = "off"
                        _log_error(
                            "ollama start_cmd exited but the "
                            "service did not come up",
                            f"see start log {log_path}")
                        return {"engine": name, "state": "off",
                                "error": "ollama start_cmd exited but "
                                         "the service did not come up"}
            if name == "ollama" and up and not resident:
                # Serve just came up through start_cmd; verify the
                # socket before loading a model into it.
                exposed = self._refuse_if_exposed(name)
                if exposed:
                    return exposed
                target = model or (models[0] if models else None)
                if target and target in models:
                    try:
                        loaded = self._load_ollama_model(
                            target, generation)
                    except Exception as error:
                        if self._superseded(generation):
                            return {"engine": name, "state": "off",
                                    "error": "superseded by a "
                                             "newer request"}
                        # A load error (corrupt weights, OOM) will
                        # not fix itself on retry: report it now.
                        self.state[name]["state"] = "off"
                        _log_error("ollama load failed", error)
                        return {"engine": name, "state": "off",
                                "error": "ollama load failed"}
                    if not loaded:
                        return {"engine": name, "state": "off",
                                "error": "superseded by a "
                                         "newer request"}
                elif target:
                    self.state[name]["state"] = "off"
                    return {"engine": name, "state": "off",
                            "error": "model not available in Ollama"}
            if resident or (name == "comfyui" and up):
                exposed = self._refuse_if_exposed(name)
                if exposed:
                    return exposed
                self.state[name]["state"] = "off"
                self.refresh()
                return {"engine": name, "state": "loaded",
                        "model": resident}
            time.sleep(2)

        self.state[name]["state"] = "off"
        return {"engine": name, "state": "off", "error": "timeout"}

    def stop(self, name):
        # Public stop cancels any loading operation first.
        with self.state_lock:
            self.generation += 1
            self.active_operation = None
        return self._stop_engine(name)

    def _stop_engine(self, name):
        # Checkpoint agent memory before any aggressive unload:
        # public stop, the never-together guard stopping the
        # partner, a wrapper restart, an exposed engine being
        # stopped. Only when the engine is actually up, so stopping
        # an already-off engine stays instant and checkpoint-free.
        # Best effort: protect_agent_memory never raises.
        if self.is_up(name):
            protect_agent_memory(self.config)
        # stop_cmd lets the manager stop an engine it did not start,
        # for example Basalt's wrapper or Ollama under systemd.
        # Real commands live in the server config, not in git.
        command = self.definitions[name].get("stop_cmd")
        if command:
            try:
                subprocess.run(command, shell=True, timeout=60,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            except Exception:
                pass

        proc = self.state[name].get("proc")
        proc_was_running = bool(proc and proc.poll() is None)
        if proc_was_running:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()

        self.state[name]["proc"] = None

        # Never report "off" on faith. Verify the engine is really
        # down, and say so honestly if it is still running.
        if self.is_up(name):
            if command or proc_was_running:
                for _ in range(15):
                    time.sleep(1)
                    if not self.is_up(name):
                        break
            if self.is_up(name):
                self.refresh()
                return {"engine": name,
                        "state": self.state[name]["state"],
                        "error": "still running: stop_cmd did not "
                                 "stop it"}

        disabled = bool(self.definitions[name].get("disabled"))
        self.state[name]["state"] = "disabled" if disabled else "off"
        self.state[name]["up"] = False
        self.state[name]["model"] = None
        self.state[name]["local_only"] = None
        return {"engine": name, "state": self.state[name]["state"]}
