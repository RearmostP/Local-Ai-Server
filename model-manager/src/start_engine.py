"""Starting an engine: validation, guard, load, verify.

The start half of Engines (see engines.py for state and the
concurrency contract). A newer start supersedes a loading one:
generation is bumped before the operation lock is taken, long
waits release the lock, and every step re-checks superseded
before it initiates anything. Only the newest generation may
spawn a wrapper or load a model, which is what keeps Basalt
and Ollama from ever loading together even though waits no
longer hold the lock.

Engine on is not model loaded: start(name) with no model only
brings the process up (Basalt's start_cmd carries --lazy, so
its API answers unloaded; Ollama serve alone loads nothing)
and reports "on". A model loads only when the request names
one, which is what the UI's Load button sends: Basalt through
POST /v1/load on the already-up wrapper, Ollama through
/api/generate with keep_alive. The engine button in the UI
sends no model, so turning Basalt on no longer fills VRAM.
"""
import os
import re
import subprocess
import threading
import time

import probes
from errors import log_private
from guards import guard_never_together

WRAPPER_LOAD_TIMEOUT_SECONDS = 360  # was 180 polls x 2s


class StartMixin:
    def start(self, name, model=None):
        # Newest click wins. Bump the generation; the loading
        # operation notices within its short poll (Ollama load) or
        # its probe loop (wrapper start), whose waits release the
        # lock, and exits without touching the newer operation's
        # state. No synchronous stop of the previous engine here:
        # that blocked the new click behind a stop, and the guard
        # in _start_locked stops the partner before loading anyway.
        with self.state_lock:
            self.generation += 1
            generation = self.generation
            self.active_operation = (name, generation)
            self._last_start_operation = (name, generation)
        self._invalidate_refresh()
        with self.lock:
            # A stop of this engine may still be running (its
            # stop_cmd could kill a just-started wrapper). Wait
            # for it, releasing the lock, unless superseded.
            while not self._superseded(generation):
                with self.state_lock:
                    stopping = name in self._stopping
                if not stopping:
                    break
                self._sleep_releasing(0.2)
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
                # Clear our own "loading" even when superseded:
                # ownership by generation means this cannot clear
                # a newer load, and leaving it was the stuck-
                # "loading" bug.
                self._clear_loading(name, generation)
                self._invalidate_refresh()
                self._invalidate_is_up(name)

    def _superseded_cleanup(self, name, generation):
        """Clean up after a superseded load of `name`.

        If a newer start operation is for this same engine, it
        owns the engine now (it will restart/load it); stopping
        here could kill what it just loaded. In every other case
        (newer start for the partner, a stop, an emergency
        unload, or a newer start that already finished without
        loading this engine) this operation's wrapper/model must
        not be left running behind the superseding request, so
        stop it if it is actually up or its process is alive.
        The per-engine stop serialization makes this safe against
        a stop/guard already working on the same engine.
        """
        self._clear_loading(name, generation)
        with self.state_lock:
            last = self._last_start_operation
        if last is not None and last[0] == name \
                and last[1] > generation:
            return
        proc = self.state[name].get("proc")
        proc_alive = proc is not None and proc.poll() is None
        self._invalidate_is_up(name)
        if proc_alive or self.is_up(name):
            self._stop_engine(name)

    def _load_ollama_model(self, model, generation=None,
                           timeout=600, poll_seconds=0.5):
        """Ask Ollama to load a model into VRAM and keep it there.

        The generate call runs in a worker thread and this waits
        with a short poll, releasing the operation lock while
        waiting, so a newer click (or stop) supersedes the wait
        within poll_seconds instead of being blocked behind the
        operation lock for the whole load (up to 600s). Returns
        True when loaded, False when superseded; raises the load
        error otherwise. A superseded worker may still finish
        server-side, but the superseding start stops Ollama
        through the never-together guard before loading its own
        engine (and _superseded_cleanup stops it otherwise), so
        the two never sit in VRAM together.
        """
        url = self.definitions["ollama"]["url"].rstrip("/")
        outcome = {}

        def load():
            try:
                probes.post_json(url + "/api/generate",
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
            if not worker.is_alive():
                if "error" in outcome:
                    raise outcome["error"]
                return True
            if generation is not None and self._superseded(generation):
                return False
            if time.monotonic() >= deadline:
                raise TimeoutError("ollama load timed out")
            self._sleep_releasing(poll_seconds)

    def _load_basalt_model(self, model, generation=None,
                           timeout=600, poll_seconds=0.5):
        """Ask the up Basalt wrapper to load its model (POST
        /v1/load). The wrapper started with --lazy, so this is
        the explicit load the UI's Load button means; the call
        blocks server-side until resident, hence the worker
        thread + superseded poll, same as Ollama. Returns True
        when loaded, False when superseded; raises on error."""
        url = self.definitions["basalt"]["url"].rstrip("/")
        outcome = {}

        def load():
            try:
                probes.post_json(url + "/v1/load",
                                 {"model": model},
                                 timeout=timeout)
                outcome["loaded"] = True
            except Exception as error:  # re-raised in the waiter
                outcome["error"] = error

        worker = threading.Thread(target=load, daemon=True,
                                  name="basalt-load")
        worker.start()
        deadline = time.monotonic() + timeout
        while True:
            if not worker.is_alive():
                if "error" in outcome:
                    raise outcome["error"]
                return True
            if generation is not None and self._superseded(generation):
                return False
            if time.monotonic() >= deadline:
                raise TimeoutError("basalt load timed out")
            self._sleep_releasing(poll_seconds)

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

    def _validate_model(self, name, model, up, resident, models,
                        loaded=()):
        """Error dict for an unsupported model request, else None.

        Runs before the never-together guard, so a bad request
        never stops the currently loaded engine first.
        """
        if not model:
            return None
        # Truthful state in the refusal: a resident model stays
        # loaded, the bad request changed nothing.
        state = "loaded" if resident else "on" if up else "off"
        if name == "ollama":
            # Only validate against a live list; when Ollama is
            # down the start loop validates once it answers.
            if up and model not in models and model not in loaded:
                return {"engine": name, "state": state,
                        "error": "model not available in Ollama"}
            return None
        if name == "basalt":
            supported = {self._configured_model(name), resident,
                         *loaded}
            if model in supported:
                return None
            return {"engine": name, "state": state,
                    "error": "unsupported model for basalt: its "
                             "start_cmd names a fixed model"}
        return {"engine": name, "state": state,
                "error": f"unsupported model for {name}"}

    def _refuse_if_exposed(self, name, generation=None):
        """Error dict (after stopping) if the engine is exposed.

        Trust the socket, not the command line: if the engine
        bound a non-local address anyway, stop it and say so
        instead of reporting it loaded. Fail closed: a socket
        table that cannot be read also refuses. Every path that
        returns "loaded" goes through here.
        """
        if self._local_only(name) is True:
            return None
        log_private(f"{name} bound a non-local address or could "
                    "not be verified local; stopping it",
                    "listener check failed")
        self._stop_engine(name, generation=generation)
        if generation is not None:
            self._clear_loading(name, generation)
        self.state[name]["state"] = "off"
        return {"engine": name, "state": "off",
                "error": f"{name} bound a non-local address or "
                         "could not be verified local; stopped. "
                         "Engines must listen on 127.0.0.1 only"}

    def _truthful_result(self, name, expect_loaded=True):
        """Result dict from a forced refresh, never assumed loaded.

        The model can fall asleep or die between the load probe
        and now; reporting "loaded" anyway would lie to the UI.
        An engine-only start expects "on" (or "loaded" if a
        model was already resident and stays): up with no model
        is success there, not an error.
        """
        self.refresh(force=True)
        entry = self.state[name]
        result = {"engine": name, "state": entry["state"],
                  "model": entry["model"],
                  "loaded_models": list(
                      entry.get("loaded_models") or [])}
        if expect_loaded and entry["state"] != "loaded":
            result["error"] = f"{name} is not loaded after start"
        elif not expect_loaded and entry["state"] not in (
                "on", "loaded"):
            result["error"] = f"{name} did not come up"
        return result

    def _start_locked(self, name, model, generation):
        if self.definitions[name].get("disabled"):
            return {"engine": name, "state": "disabled",
                    "error": f"{name} is disabled in config"}
        up, resident, models, loaded = self.probe(name)
        invalid = self._validate_model(name, model, up, resident,
                                       models, loaded)
        if invalid:
            return invalid
        stopped_partner = []

        def stop_partner(other):
            stopped_partner.append(other)
            return self._stop_engine(other, generation=generation)

        refusal = guard_never_together(
            name, self.is_up, stop_partner,
            should_abort=lambda: self._superseded(generation),
            wait=self._sleep_releasing)
        if self._superseded(generation):
            return {"engine": name, "state": "off",
                    "error": "superseded by a newer request"}
        if refusal:
            return {"engine": name, "state": "off", "error": refusal}

        # No checkpoint here: stopping an engine checkpoints first
        # (see _stop_engine), which covers the guard stopping the
        # partner and a wrapper restart below. A start that stops
        # nothing unloads nothing.
        # Re-probe only if the guard actually stopped something
        # (time passed, state may have changed); otherwise the
        # probe above is still current.
        if stopped_partner:
            up, resident, models, loaded = self.probe(name)
        # Already resident (any of several Ollama models, not
        # only the first): nothing to load again.
        if resident and (not model or model in loaded):
            exposed = self._refuse_if_exposed(name, generation)
            if exposed:
                return exposed
            return self._truthful_result(name)

        if name == "ollama" and up:
            return self._start_ollama_up(name, model, models,
                                         generation)

        if up and name == "basalt":
            # Wrapper up (--lazy), model not resident. No model
            # asked: the engine is already on, nothing to do and
            # nothing to load. A model asked: load it into the
            # running wrapper through /v1/load, no restart.
            exposed = self._refuse_if_exposed(name, generation)
            if exposed:
                return exposed
            if not model:
                return self._truthful_result(
                    name, expect_loaded=False)
            return self._load_into_up_basalt(model, generation)

        command = self.definitions[name].get("start_cmd")
        if not command:
            return {"engine": name, "state": "off",
                    "error": "no start_cmd in config"}
        if probes.binds_wildcard(command):
            # Engines are internal only; the agents reach them on
            # 127.0.0.1. A start_cmd binding every interface, in
            # any spelling (0.0.0.0, ::, [::], 0, *), is refused.
            # The listener itself is also verified after start.
            return {"engine": name, "state": "off",
                    "error": "start_cmd binds a wildcard address; "
                             "engines must listen on 127.0.0.1 only"}

        if self._superseded(generation):
            return {"engine": name, "state": "off",
                    "error": "superseded by a newer request"}
        self._set_loading(name, generation)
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
            self._invalidate_is_up(name)
            if self._superseded(generation):
                # Stop/newer click landed between decision and
                # Popen: do not leave a wrapper running behind it
                # (unless the newer operation owns this engine).
                self._superseded_cleanup(name, generation)
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
        except Exception as error:
            self._clear_loading(name, generation)
            log_private(f"could not run {name} start_cmd", error)
            return {"engine": name, "state": "off",
                    "error": "could not run start_cmd"}
        return self._wait_for_wrapper(name, model, generation,
                                      log_path)

    def _load_into_up_basalt(self, model, generation):
        """Basalt wrapper is up unloaded; load the named model."""
        if self._superseded(generation):
            return {"engine": "basalt", "state": "on",
                    "error": "superseded by a newer request"}
        self._set_loading("basalt", generation)
        try:
            loaded = self._load_basalt_model(model, generation)
        except Exception as error:
            self._clear_loading("basalt", generation)
            if self._superseded(generation):
                self._superseded_cleanup("basalt", generation)
                return {"engine": "basalt", "state": "off",
                        "error": "superseded by a newer request"}
            log_private("basalt load failed", error)
            return {"engine": "basalt", "state": "on",
                    "error": "basalt load failed"}
        if not loaded:
            self._superseded_cleanup("basalt", generation)
            return {"engine": "basalt", "state": "off",
                    "error": "superseded by a newer request"}
        exposed = self._refuse_if_exposed("basalt", generation)
        if exposed:
            return exposed
        self._clear_loading("basalt", generation)
        return self._truthful_result("basalt")

    def _start_ollama_up(self, name, model, models, generation):
        """Ollama serve is up; load the named model, if any.

        No model named means engine-only start, same as Basalt:
        serve stays up with nothing resident, state "on". The
        first listed model is no longer auto-loaded.
        """
        # An already-up Ollama started outside the manager with
        # a wildcard host must be stopped, not loaded into.
        exposed = self._refuse_if_exposed(name, generation)
        if exposed:
            return exposed
        if not model:
            return self._truthful_result(name, expect_loaded=False)
        # Only a model Ollama actually lists; never let
        # /api/generate silently pull one.
        target = model
        if target not in models:
            return {"engine": name, "state": "on",
                    "error": "model not available in Ollama"}
        if self._superseded(generation):
            return {"engine": name, "state": "off",
                    "error": "superseded by a newer request"}
        self._set_loading(name, generation)
        try:
            loaded = self._load_ollama_model(target, generation)
        except Exception as error:
            self._clear_loading(name, generation)
            if self._superseded(generation):
                self._superseded_cleanup(name, generation)
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
            log_private("ollama load failed", error)
            return {"engine": name, "state": "on",
                    "error": "ollama load failed"}
        if not loaded:
            self._superseded_cleanup(name, generation)
            return {"engine": name, "state": "off",
                    "error": "superseded by a newer request"}
        exposed = self._refuse_if_exposed(name, generation)
        if exposed:
            return exposed
        self._clear_loading(name, generation)
        return self._truthful_result(name)

    def _wait_for_wrapper(self, name, model, generation, log_path):
        """Probe loop after start_cmd, until resident or timeout.

        Sleeps release the operation lock; superseded is checked
        every iteration before anything is initiated.
        """
        exited_clean_polls = 0
        deadline = time.monotonic() + WRAPPER_LOAD_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._superseded(generation):
                self._superseded_cleanup(name, generation)
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
            up, resident, models, loaded = self.probe(name)
            proc = self.state[name].get("proc")
            returncode = proc.poll() if proc is not None else None
            if returncode is not None and not resident:
                failure = self._wrapper_exited(
                    name, generation, log_path, returncode, up,
                    exited_clean_polls)
                if isinstance(failure, dict):
                    return failure
                exited_clean_polls = failure
            if name == "ollama" and up and not resident and model:
                # Serve just came up through start_cmd; verify the
                # socket before loading a model into it.
                result = self._load_into_fresh_ollama(
                    name, model, models, generation)
                if result is not None:
                    return result
                up, resident, models, loaded = self.probe(name)
            if name == "basalt" and up and not resident and model:
                # Wrapper just came up unloaded (--lazy) and a
                # model was named: load it explicitly.
                exposed = self._refuse_if_exposed(name, generation)
                if exposed:
                    return exposed
                return self._load_into_up_basalt(model, generation)
            if resident or (name == "comfyui" and up):
                exposed = self._refuse_if_exposed(name, generation)
                if exposed:
                    return exposed
                self._clear_loading(name, generation)
                return self._truthful_result(name)
            if up and not model:
                # Engine-only start: process up, no model asked,
                # none loaded. That is the whole request.
                exposed = self._refuse_if_exposed(name, generation)
                if exposed:
                    return exposed
                self._clear_loading(name, generation)
                return self._truthful_result(
                    name, expect_loaded=False)
            self._sleep_releasing(2)

        self._clear_loading(name, generation)
        return {"engine": name, "state": "off", "error": "timeout"}

    def _wrapper_exited(self, name, generation, log_path,
                        returncode, up, exited_clean_polls):
        """start_cmd process exited before a resident model.

        Returns an error dict to return to the caller, or the
        updated clean-exit poll count to keep waiting.
        """
        if returncode != 0:
            # start_cmd itself failed: a dead Basalt wrapper,
            # or systemctl refusing (no sudoers entry, unit
            # masked). Say so now instead of timing out.
            self._clear_loading(name, generation)
            log_private(
                f"{name} start_cmd exited with code "
                f"{returncode} during load",
                f"see start log {log_path}")
            return {"engine": name, "state": "off",
                    "error": f"{name} start_cmd exited with "
                             f"code {returncode} during load"}
        if name != "ollama" and not up:
            # A direct wrapper exiting cleanly before it
            # answers is still a failed start.
            self._clear_loading(name, generation)
            log_private(f"{name} exited during load",
                        f"see start log {log_path}")
            return {"engine": name, "state": "off",
                    "error": f"{name} exited during load"}
        if name == "ollama" and not up:
            # systemctl start exited 0 but serve never came
            # up (unit died right after). Give it a short
            # grace, then report instead of 6 minutes.
            exited_clean_polls += 1
            if exited_clean_polls >= 5:
                self._clear_loading(name, generation)
                log_private(
                    "ollama start_cmd exited but the "
                    "service did not come up",
                    f"see start log {log_path}")
                return {"engine": name, "state": "off",
                        "error": "ollama start_cmd exited but "
                                 "the service did not come up"}
        return exited_clean_polls

    def _load_into_fresh_ollama(self, name, model, models,
                                generation):
        """Load a model into an Ollama serve that just came up.

        Returns a result dict to return to the caller, or None
        to keep probing (model loaded; resident check follows).
        """
        exposed = self._refuse_if_exposed(name, generation)
        if exposed:
            return exposed
        target = model
        if target and target in models:
            try:
                loaded = self._load_ollama_model(target, generation)
            except Exception as error:
                if self._superseded(generation):
                    self._superseded_cleanup(name, generation)
                    return {"engine": name, "state": "off",
                            "error": "superseded by a "
                                     "newer request"}
                # A load error (corrupt weights, OOM) will
                # not fix itself on retry: report it now.
                self._clear_loading(name, generation)
                log_private("ollama load failed", error)
                return {"engine": name, "state": "off",
                        "error": "ollama load failed"}
            if not loaded:
                self._superseded_cleanup(name, generation)
                return {"engine": name, "state": "off",
                        "error": "superseded by a newer request"}
            return None
        if target:
            self._clear_loading(name, generation)
            return {"engine": name, "state": "on",
                    "error": "model not available in Ollama"}
        return None
