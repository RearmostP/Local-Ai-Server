"""Stopping engines, unloading models and emergency unload.

The stop half of Engines (see engines.py for state and the
concurrency contract). Stops of one engine are serialized per
engine: a second stop (public stop, guard, exposed-engine
enforcement, emergency) waits for the first instead of running
stop_cmd twice in parallel, and a start waits for its engine's
stop before loading. Long waits release the operation lock.

Unload is not stop: it drops the resident model from VRAM and
leaves the engine process up in state "on", ready for an
explicit Load. Stop turns the engine itself off.
"""
import subprocess
import threading
import time

import probes
from errors import log_private
from guards import protect_agent_memory
from memory import memory_snapshot

# Emergency unload order: the heavy VRAM engines first, then
# anything else, disabled/stray engines last.
_EMERGENCY_ORDER = {"basalt": 0, "ollama": 1}


class StopMixin:
    def stop(self, name):
        # Public stop cancels any loading operation first.
        with self.state_lock:
            self.generation += 1
            self.active_operation = None
            self._last_cancel_generation = self.generation
        self._invalidate_refresh()
        return self._stop_engine(name)

    def unload_model(self, name):
        """Unload the resident model; the engine stays on.

        Basalt: POST /v1/unload on the wrapper. Ollama:
        /api/generate with keep_alive 0 per resident model.
        Cancels any loading operation first, checkpoints agent
        memory, and verifies nothing is resident afterwards
        while the process still answers. An engine that is off
        or already model-less is reported truthfully, unchanged.
        """
        with self.state_lock:
            self.generation += 1
            self.active_operation = None
            self._last_cancel_generation = self.generation
        self._invalidate_refresh()
        up, resident, _models, loaded = self.probe(name)
        if not up:
            return {"engine": name, "state": "off",
                    "error": f"{name} is off, no model to unload"}
        if not resident:
            return {"engine": name, "state": "on",
                    "model": None, "loaded_models": []}
        with self._lock_released():
            protect_agent_memory(self.config)
        url = self.definitions[name]["url"].rstrip("/")
        try:
            if name == "basalt":
                probes.post_json(url + "/v1/unload", {},
                                 timeout=120)
            elif name == "ollama":
                for model in loaded:
                    probes.post_json(
                        url + "/api/generate",
                        {"model": model, "keep_alive": 0},
                        timeout=120)
            else:
                return {"engine": name,
                        "state": self.state[name]["state"],
                        "error": f"unload not supported for {name}"}
        except Exception as error:
            log_private(f"{name} unload failed", error)
            self.refresh(force=True)
            return {"engine": name,
                    "state": self.state[name]["state"],
                    "error": f"{name} unload failed"}
        # Verify, do not trust the call: resident must be gone
        # and the engine must still answer (state "on").
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self._invalidate_is_up(name)
            up, resident, _m, _l = self.probe(name)
            if up and not resident:
                break
            time.sleep(1)
        self.refresh(force=True)
        entry = self.state[name]
        result = {"engine": name, "state": entry["state"],
                  "model": entry["model"],
                  "loaded_models": list(
                      entry.get("loaded_models") or [])}
        if entry["state"] == "loaded":
            result["error"] = f"{name} model still resident " \
                              "after unload"
        elif entry["state"] != "on":
            result["error"] = f"{name} did not stay on after " \
                              "unload"
        return result

    def _claim_stop(self, name, generation):
        """Serialize stops of one engine.

        Returns (owned, superseded_result). Waits, releasing the
        operation lock, while another thread stops this engine;
        a superseded caller gives up waiting and lets the newer
        operation deal with the engine. A nested stop from the
        owning thread proceeds without owning the claim.
        """
        thread_id = threading.get_ident()
        while True:
            with self.state_lock:
                owner = self._stopping.get(name)
                if owner is None:
                    self._stopping[name] = thread_id
                    return True, None
                if owner == thread_id:
                    return False, None
            if generation is not None and self._superseded(generation):
                return False, {
                    "engine": name,
                    "state": self.state[name]["state"],
                    "error": "superseded by a newer request"}
            self._sleep_releasing(0.2)

    def _stop_engine(self, name, checkpoint=True, generation=None):
        owned, superseded = self._claim_stop(name, generation)
        if superseded is not None:
            return superseded
        try:
            return self._stop_engine_claimed(name, checkpoint,
                                             generation)
        finally:
            if owned:
                with self.state_lock:
                    if self._stopping.get(name) == \
                            threading.get_ident():
                        del self._stopping[name]
            self._invalidate_refresh()
            self._invalidate_is_up(name)

    def _stop_engine_claimed(self, name, checkpoint, generation):
        # Checkpoint agent memory before any aggressive unload:
        # public stop, the never-together guard stopping the
        # partner, a wrapper restart, an exposed engine being
        # stopped. Only when the engine is actually up, so stopping
        # an already-off engine stays instant and checkpoint-free.
        # Best effort: protect_agent_memory never raises.
        # Emergency unload checkpoints once for all engines and
        # passes checkpoint=False here to avoid repeating it.
        if checkpoint and self.is_up(name):
            with self._lock_released():
                protect_agent_memory(self.config)
        # stop_cmd lets the manager stop an engine it did not start,
        # for example Basalt's wrapper or Ollama under systemd.
        # Real commands live in the server config, not in git.
        command = self.definitions[name].get("stop_cmd")
        if command:
            try:
                with self._lock_released():
                    result = subprocess.run(
                        command, shell=True, timeout=60,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
                if result.returncode != 0:
                    log_private(
                        f"{name} stop_cmd failed",
                        f"exit code {result.returncode}")
            except Exception as error:
                log_private(f"{name} stop_cmd failed", error)

        proc = self.state[name].get("proc")
        proc_was_running = bool(proc and proc.poll() is None)
        if proc_was_running:
            proc.terminate()
            try:
                with self._lock_released():
                    proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    with self._lock_released():
                        proc.wait(timeout=5)
                except Exception as error:
                    log_private(f"{name} process did not exit "
                                "after kill", error)

        self.state[name]["proc"] = None
        self._invalidate_is_up(name)

        # Never report "off" on faith. Verify the engine is really
        # down, and say so honestly if it is still running.
        if self.is_up(name) and (command or proc_was_running):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if generation is not None and \
                        self._superseded(generation):
                    return {"engine": name,
                            "state": self.state[name]["state"],
                            "error": "superseded by a newer request"}
                self._sleep_releasing(1)
                self._invalidate_is_up(name)
                if not self.is_up(name):
                    break
        if self.is_up(name):
            self.refresh(force=True)
            return {"engine": name,
                    "state": self.state[name]["state"],
                    "error": "still running: stop_cmd did not "
                             "stop it"}

        disabled = bool(self.definitions[name].get("disabled"))
        self.state[name]["state"] = "disabled" if disabled else "off"
        self.state[name]["up"] = False
        self.state[name]["model"] = None
        self.state[name]["loaded_models"] = []
        self.state[name]["local_only"] = None
        with self.state_lock:
            self._loading_owner.pop(name, None)
        return {"engine": name, "state": self.state[name]["state"]}

    def emergency_unload(self):
        """Unload everything: every engine, VRAM and RAM.

        Checkpoint agent memory once, cancel any loading
        operation, then stop every configured engine, including
        a disabled one if a stray process answers. The
        manager/agents/tools/web services themselves stay up,
        so the interface survives to report the result. RAM here
        means the engines' resident models/weights; no
        drop_caches (that needs sudo and only evicts page cache
        anyway). When VRAM cannot be measured at all (no
        nvidia-smi / no GPU), that is reported as unknown, not
        as a failure: ok then depends on the engines being down.
        """
        before = memory_snapshot()
        with self.state_lock:
            self.generation += 1
            self.active_operation = None
            self._last_cancel_generation = self.generation
        self._invalidate_refresh()

        names = list(self.definitions)
        # Heavy engines first (basalt, then ollama), then any
        # other enabled engine by name, disabled/stray ones last.
        names.sort(key=lambda n: (
            bool(self.definitions[n].get("disabled")),
            _EMERGENCY_ORDER.get(n, 2), n))
        any_up = any(self.is_up(name) for name in names)
        checkpoint = protect_agent_memory(self.config) if any_up \
            else {"checkpoint": "no engine up"}

        results = {}
        for name in names:
            results[name] = self._stop_engine(name, checkpoint=False)

        # Verify, do not trust stop results alone: wait for every
        # engine port to go quiet and VRAM to actually drain.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self._invalidate_is_up()
            if not any(self.is_up(name) for name in names):
                break
            time.sleep(1)
        after = memory_snapshot()
        # VRAM can lag a moment behind process exit; one recheck.
        if (after["vram_used_mib"] or 0) > 1024:
            time.sleep(2)
            after = memory_snapshot()

        self.refresh(force=True)
        self._invalidate_is_up()
        still_up = [name for name in names if self.is_up(name)]
        vram_used = after["vram_used_mib"]
        vram_unknown = vram_used is None
        vram_free = None if vram_unknown else vram_used <= 1024

        def freed(before_value, after_value):
            if before_value is None or after_value is None:
                return None
            return max(0, before_value - after_value)

        freed_vram = freed(before["vram_used_mib"],
                           after["vram_used_mib"])
        # RAM freed = available memory grew.
        freed_ram_kb = None
        if before["ram_available_kb"] is not None and \
                after["ram_available_kb"] is not None:
            freed_ram_kb = max(
                0, after["ram_available_kb"]
                - before["ram_available_kb"])

        ok = not still_up and (vram_unknown or vram_free)
        result = {
            "ok": ok,
            "engines": results,
            "still_up": still_up,
            "checkpoint": checkpoint,
            "before": before,
            "after": after,
            "freed": {
                "vram_mib": freed_vram,
                "ram_mib": round(freed_ram_kb / 1024)
                if freed_ram_kb is not None else None,
            },
            "vram_free": vram_free,
            "vram_unknown": vram_unknown,
        }
        if not ok:
            result["error"] = (
                "emergency unload incomplete: "
                + (", ".join(still_up) + " still up"
                   if still_up else
                   f"VRAM still {vram_used} MiB used"))
        self._invalidate_refresh()
        return result
