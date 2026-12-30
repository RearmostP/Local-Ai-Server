"""Protection mechanisms of the model manager.

Rules that exist so whole classes of problems cannot happen,
including problems nobody has thought of yet.
"""
import time
import urllib.request

from errors import log_private
from tokens import read_token

# Basalt and Ollama never run in parallel. Ever.
# There is no need for it, and it prevents unwanted problems.
NEVER_TOGETHER = [("basalt", "ollama")]


def guard_never_together(name, engine_up, stop_engine,
                         should_abort=None, wait=None):
    """Refuse to start `name` while its forbidden partner is up.

    Tries to stop the partner first. If it will not stop,
    returns a refusal message instead of starting anyway.
    `should_abort` (a newer request superseded this start) ends
    the wait early with a refusal; the caller reports superseded.
    `wait` lets the caller sleep without holding its operation
    lock; it defaults to a plain sleep.
    """
    wait = wait or time.sleep
    should_abort = should_abort or (lambda: False)
    for first, second in NEVER_TOGETHER:
        if name == first:
            other = second
        elif name == second:
            other = first
        else:
            continue

        if not engine_up(other):
            continue

        stop_engine(other)
        deadline = time.monotonic() + 30
        while engine_up(other):
            if should_abort():
                return f"refused: start of {name} superseded"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            wait(min(1, remaining))

        if engine_up(other):
            return (f"refused: {other} still up, "
                    f"{name} and {other} never run together")
    return None


def protect_agent_memory(config):
    """Before an aggressive unload, ask agents to checkpoint memory.

    Best effort: if the agents service is down, report and continue.
    Agent memory must not be lost because an engine was unloaded.
    """
    url = config.get("agents_url")
    if not url:
        return {"checkpoint": "no agents_url in config"}
    headers = {"Content-Type": "application/json"}
    token = read_token(config, "internal_token_file")
    if token:
        headers["X-Internal-Token"] = token
    try:
        request = urllib.request.Request(
            url + "/checkpoint", data=b"{}", headers=headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            return {"checkpoint": response.status}
    except Exception as error:
        log_private("agent checkpoint failed", error)
        return {"checkpoint": "failed"}
