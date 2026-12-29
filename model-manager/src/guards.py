"""Protection mechanisms of the model manager.

Rules that exist so whole classes of problems cannot happen,
including problems nobody has thought of yet.
"""
import time
import urllib.request

# Basalt and Ollama never run in parallel. Ever.
# There is no need for it, and it prevents unwanted problems.
NEVER_TOGETHER = [("basalt", "ollama")]


def guard_never_together(name, engines, engine_up, stop_engine):
    """Refuse to start `name` while its forbidden partner is up.

    Tries to stop the partner first. If it will not stop,
    returns a refusal message instead of starting anyway.
    """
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
        for _ in range(30):
            if not engine_up(other):
                break
            time.sleep(1)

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
    try:
        request = urllib.request.Request(
            url + "/checkpoint",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return {"checkpoint": response.status}
    except Exception as error:
        return {"checkpoint": f"failed: {error}"}
