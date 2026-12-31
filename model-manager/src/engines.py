"""Engines: Basalt, Ollama, ComfyUI. Runners only.

The model manager starts, stops and reports them, and owns the
VRAM lock: Basalt and Ollama never run together; starting one
stops the other first. ComfyUI is disabled in config for now:
start refuses it, status reports "disabled" (with up=true if a
stray process still answers), and stop still works through its
stop_cmd once one is defined. When it returns, its start_cmd must
listen on 127.0.0.1 only; a 0.0.0.0 bind is refused here. A newer
start request supersedes a loading one instead of queueing behind
it: clicking Basalt while Ollama is still loading stops Ollama
and loads Basalt.

State is truthful: "loaded" means a model is actually resident,
not merely that a wrapper process answers on its port. Turning
an engine on does NOT load a model (Basalt starts with --lazy,
Ollama serve alone loads nothing): an engine that is up with no
resident model reports "on", and the user loads a model
explicitly from the UI list. "off" means the process is down. Each engine is probed for its resident models (Ollama
can keep several; status reports all of them as loaded_models,
with model = the first for compatibility) and its
available models, and the last known available list is cached
so it does not vanish when the engine is stopped.

Engines are internal only: every path that would report "loaded"
first verifies from the socket itself (/proc/net/tcp{,6}) that
the engine listens on loopback only, and refresh/status report
"local_only" and stop an exposed engine that appeared outside
the manager. Verification fails closed: if the socket table
cannot be read, the engine is treated as exposed, not passed.
Errors returned to clients are generic; details (URLs, paths,
raw exceptions) go to the private server log.

This file owns state, refresh/status and the operation lock.
Probing lives in probes.py, starting in start_engine.py and
stopping / emergency unload in stop_engine.py; the two mixins
below are the rest of this class, one topic per file.

Concurrency: one start operation holds self.lock, but long
waits (guard wait, stop verification, wrapper load loop, Ollama
load poll, stop_cmd, checkpoint) release it while waiting, so a
newer click or a stop is never stuck behind a sleep. Exclusivity
is kept by generation: only the newest generation may initiate
a load, every wait re-checks superseded on wake, and a
superseded operation never touches state owned by a newer one
(loading ownership is tracked per engine by generation). Stops
of one engine are serialized per engine (see stop_engine.py),
and a start waits for a stop of its own engine to finish before
loading, so a stop_cmd cannot kill a just-started engine.
"""
import contextlib
import threading
import time

import probes
from errors import log_private
from start_engine import StartMixin
from stop_engine import StopMixin

# status/states/chat all call refresh(); probing every engine on
# every call made each chat pay several HTTP probes plus /proc
# reads. A short TTL collapses polling bursts; start/stop
# invalidate it, and paths that must report the truth right after
# a load/stop force a fresh refresh.
REFRESH_TTL_SECONDS = 1.5
# is_up is called back-to-back by guard/stop/emergency checks.
IS_UP_TTL_SECONDS = 0.5


class Engines(StartMixin, StopMixin):
    def __init__(self, config):
        self.config = config
        self.definitions = config["engines"]
        self.state = {
            name: {"state": "off", "proc": None, "up": False,
                   "model": None, "models": [], "loaded_models": [],
                   "local_only": None}
            for name in self.definitions
        }
        self.lock = threading.RLock()  # one start operation at a time
        self._op_condition = threading.Condition(self.lock)
        self.state_lock = threading.Lock()  # generation / flags only
        self.generation = 0
        # (engine, generation) of the newest start operation. The
        # generation matters: a second start for the same engine
        # must not be cleared by the first one finishing.
        self.active_operation = None
        # Last start operation even after it finished, and the
        # generation of the last stop/emergency cancel. A
        # superseded operation uses these to decide whether a
        # newer operation owns its engine (never stop it then)
        # or whether it must clean up after itself.
        self._last_start_operation = None
        self._last_cancel_generation = 0
        # engine -> generation that set state "loading". Only the
        # owner clears it, so a superseded load cannot leave
        # "loading" stuck nor clear a newer load's state.
        self._loading_owner = {}
        # engine -> thread id currently stopping it. Stops of one
        # engine serialize; starts wait for their engine's stop.
        self._stopping = {}
        # Exposed-engine enforcement from refresh(): one stop thread
        # per engine, with a cooldown so a stop that fails does not
        # turn every status poll into another stop attempt.
        self._enforcing = set()
        self._enforce_lock = threading.Lock()
        self._last_enforce = {}
        # refresh() cache: timestamp + epoch. Invalidation bumps
        # the epoch so a refresh already in flight cannot stamp
        # pre-change state as fresh when it finishes.
        self._refresh_lock = threading.Lock()
        self._refresh_at = 0.0
        self._refresh_epoch = 0
        self._is_up_cache = {}
        self._is_up_lock = threading.Lock()

    # -- lock helpers -------------------------------------------------

    def _sleep_releasing(self, seconds):
        """Sleep without holding the operation lock.

        Condition.wait releases the lock for the wait and
        reacquires it after; callers must use deadlines and
        re-check superseded, because another operation may have
        run meanwhile. Outside the lock this is a plain sleep.
        """
        if self.lock._is_owned():
            self._op_condition.wait(seconds)
        else:
            time.sleep(seconds)

    @contextlib.contextmanager
    def _lock_released(self):
        """Release the operation lock around a blocking call
        (subprocess, checkpoint HTTP) and reacquire it after."""
        if not self.lock._is_owned():
            yield
            return
        depth = self.lock._recursion_count()
        for _ in range(depth):
            self.lock.release()
        try:
            yield
        finally:
            for _ in range(depth):
                self.lock.acquire()

    def _superseded(self, generation):
        return generation != self.generation

    # -- state helpers ------------------------------------------------

    def _set_loading(self, name, generation):
        with self.state_lock:
            self._loading_owner[name] = generation
        self.state[name]["state"] = "loading"
        self._invalidate_refresh()

    def _clear_loading(self, name, generation):
        """Clear "loading" if `generation` owns it. True if cleared."""
        with self.state_lock:
            if self._loading_owner.get(name) != generation:
                return False
            del self._loading_owner[name]
        if self.state[name]["state"] == "loading":
            self.state[name]["state"] = "off"
        return True

    def _invalidate_refresh(self):
        with self.state_lock:
            self._refresh_epoch += 1
            self._refresh_at = 0.0

    def _invalidate_is_up(self, name=None):
        with self._is_up_lock:
            if name is None:
                self._is_up_cache.clear()
            else:
                self._is_up_cache.pop(name, None)

    # -- probes (delegated, with short memoization) -------------------

    def is_up(self, name):
        now = time.monotonic()
        with self._is_up_lock:
            cached = self._is_up_cache.get(name)
            if cached and now - cached[0] < IS_UP_TTL_SECONDS:
                return cached[1]
        up = probes.is_up(name, self.definitions)
        with self._is_up_lock:
            self._is_up_cache[name] = (time.monotonic(), up)
        return up

    def probe(self, name):
        """Return (up, resident, available, loaded_models)."""
        up, resident, models, loaded = probes.probe(
            name, self.definitions)
        with self._is_up_lock:
            self._is_up_cache[name] = (time.monotonic(), up)
        return up, resident, models, loaded

    def _local_only(self, name):
        """True/False, fail closed: unverifiable counts as exposed."""
        return probes.local_only(self.definitions[name])

    # -- refresh / status ---------------------------------------------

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
        log_private(f"{name} bound a non-local address or could "
                    "not be verified local; stopping it",
                    "listener check failed")

        def stop_exposed():
            try:
                self._stop_engine(name)
            except Exception as error:
                log_private(f"stopping exposed {name} failed", error)
            finally:
                with self._enforce_lock:
                    self._enforcing.discard(name)

        threading.Thread(target=stop_exposed, daemon=True,
                         name=f"enforce-local-{name}").start()

    def refresh(self, force=False):
        with self._refresh_lock:
            now = time.monotonic()
            with self.state_lock:
                epoch = self._refresh_epoch
                fresh = now - self._refresh_at < REFRESH_TTL_SECONDS
            if fresh and not force:
                return
            for name in self.definitions:
                self._refresh_engine(name)
            with self.state_lock:
                # Stamp fresh only if nothing invalidated the
                # cache while we were probing.
                if self._refresh_epoch == epoch:
                    self._refresh_at = time.monotonic()

    def _refresh_engine(self, name):
        entry = self.state[name]
        # Poll the wrapper: a dead child that nobody waited on
        # stays a zombie until the next stop. poll() reaps it.
        proc = entry.get("proc")
        if proc is not None and proc.poll() is not None:
            entry["proc"] = None
        up, resident, models, loaded = self.probe(name)
        entry["up"] = up
        entry["model"] = resident
        entry["loaded_models"] = list(loaded)
        if models:
            entry["models"] = models
        # Socket truth on every refresh, not only after a start
        # we performed: an engine started outside the manager
        # (systemd Ollama with a wildcard host, a stray ComfyUI)
        # must not sit exposed while status says loaded/off.
        # Unverifiable (unreadable /proc, no listener) is False:
        # fail closed, enforced below like a wildcard bind.
        entry["local_only"] = self._local_only(name) if up else None
        with self.state_lock:
            active = self.active_operation
            owner = self._loading_owner.get(name)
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
            with self.state_lock:
                self._loading_owner.pop(name, None)
            return
        if entry["state"] == "loading" and (
                active is None or active != (name, owner)):
            # Stale loading with no current operation behind it
            # (superseded or cancelled): never leave it stuck.
            entry["state"] = "off"
            with self.state_lock:
                if self._loading_owner.get(name) == owner:
                    self._loading_owner.pop(name, None)
        if entry["state"] != "loading":
            if name == "comfyui":
                entry["state"] = "loaded" if up else "off"
            elif resident:
                entry["state"] = "loaded"
            elif up:
                # Engine on, no model resident: a real state of
                # its own, not "off" (the process is up and the
                # model list is loadable) and not "loaded".
                entry["state"] = "on"
            else:
                entry["state"] = "off"

    def status(self):
        self.refresh()
        return {
            name: {"state": s["state"], "up": s["up"],
                   "model": s["model"], "models": s["models"],
                   "loaded_models": list(s.get("loaded_models")
                                         or []),
                   "local_only": s.get("local_only"),
                   "disabled": bool(
                       self.definitions[name].get("disabled")),
                   "url": self.definitions[name]["url"]}
            for name, s in self.state.items()
        }

    def states_only(self):
        self.refresh()
        return {name: s["state"] for name, s in self.state.items()}
