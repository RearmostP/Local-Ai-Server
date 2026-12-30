"""Engine probes: is it up, what model is resident, is it local?

Pure functions over the engine definitions; Engines (engines.py)
owns state and caching and delegates the actual probing here.

Loopback verification is fail closed: an engine is reported
local-only only when a listener is actually seen in
/proc/net/tcp{,6} and every listener on its port is loopback.
An unreadable /proc table, no readable table at all, or no
listener seen for an engine that answers HTTP all count as
"not verified local" (False), never as a pass. The one exception
is a table that does not exist (e.g. no tcp6 on a kernel without
IPv6): a missing table means that address family cannot have a
listener, so the remaining table decides.
"""
import glob
import ipaddress
import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlparse


def get_json(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except Exception:
        return None


def post_json(url, payload, timeout=30):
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


def binds_wildcard(command):
    return bool(command and _WILDCARD_BIND.search(command))


def proc_address_is_loopback(hex_addr):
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


def listener_is_local(port, proc_paths=("/proc/net/tcp",
                                         "/proc/net/tcp6")):
    """True only if a listener on `port` is seen and all are local.

    Reads /proc/net/tcp{,6} instead of trusting the command line:
    the guard that matters is what actually bound. False if any
    listener on the port is non-loopback (even beside a loopback
    one), if an existing table cannot be read, if no table can be
    read at all, or if no listener is seen. Fail closed in every
    "could not tell" case; see the module docstring for the one
    missing-table exception.
    """
    seen = False
    readable = 0
    for path in proc_paths:
        try:
            with open(path, encoding="utf-8") as proc_file:
                lines = proc_file.read().splitlines()[1:]
        except FileNotFoundError:
            continue  # no such address family; cannot hide a listener
        except OSError:
            return False  # exists but unreadable: cannot verify
        readable += 1
        for line in lines:
            parts = line.split()
            if len(parts) < 4 or parts[3] != "0A":  # LISTEN
                continue
            addr, sep, hexport = parts[1].rpartition(":")
            if not sep:
                return False  # malformed listener line: cannot verify
            try:
                if int(hexport, 16) != port:
                    continue
            except ValueError:
                return False
            seen = True
            if not proc_address_is_loopback(addr):
                return False
    if not readable:
        return False
    return seen


def local_only(definition):
    """True/False: is this engine verified loopback-only?

    False when the URL has no port to check: unverifiable is
    treated as exposed, not as a pass.
    """
    port = urlparse(definition["url"]).port
    if not port:
        return False
    return listener_is_local(port)


# Per-engine liveness probe. A single generic path is wrong:
# Ollama answers 404 on /v1/models and /, so probing those made
# a running Ollama invisible to the never-together guard and to
# stop verification.
UP_PATHS = {
    "basalt": "/v1/models",
    "ollama": "/api/tags",
    "comfyui": "/",
}


def is_up(name, definitions):
    url = definitions[name]["url"].rstrip("/")
    path = UP_PATHS.get(name, "/v1/models")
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


def _unique_names(names):
    """Non-empty names, de-duplicated, order preserved."""
    seen, unique = set(), []
    for name in names:
        if name and name not in seen:
            seen.add(name)
            unique.append(name)
    return unique


def _probe_basalt(definitions):
    """Resident models from /v1/models status, not just port open."""
    url = definitions["basalt"]["url"].rstrip("/")
    data = get_json(url + "/v1/models")
    if data is None:
        # Wrapper down: available models are the weight files.
        weights = definitions["basalt"].get("weights_dir", "")
        models = [os.path.basename(p)[:-len(".basalt")]
                  for p in sorted(glob.glob(
                      os.path.join(weights, "*.basalt")))]
        return False, None, models, []
    models, loaded = [], []
    for item in data.get("data", []):
        models.append(item.get("id"))
        status = (item.get("status") or {}).get("value")
        if status == "loaded" and not item.get("asleep"):
            loaded.append(item.get("id"))
    loaded = _unique_names(loaded)
    return True, (loaded[0] if loaded else None), \
        [m for m in models if m], loaded


def _probe_ollama(definitions):
    """Resident models from /api/ps, available from /api/tags.

    Ollama can keep several models resident at once; report all
    of them, not only the first /api/ps entry.
    """
    url = definitions["ollama"]["url"].rstrip("/")
    tags = get_json(url + "/api/tags")
    if tags is None:
        return False, None, [], []
    models = [m.get("name") for m in tags.get("models", [])]
    ps = get_json(url + "/api/ps") or {}
    loaded = _unique_names(
        m.get("name") for m in ps.get("models", []))
    return True, (loaded[0] if loaded else None), \
        [m for m in models if m], loaded


def probe(name, definitions):
    """Return (up, resident_model, available_models, loaded_models).

    resident_model is loaded_models[0] (or None), kept for the
    callers that only need "the" model; loaded_models is the
    full resident list status reports.
    """
    if name == "basalt":
        return _probe_basalt(definitions)
    if name == "ollama":
        return _probe_ollama(definitions)
    # ComfyUI has no resident-model notion here; up is loaded.
    return is_up(name, definitions), None, [], []
