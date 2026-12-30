"""Proxy API calls to the agents service and the model manager.

The browser only ever talks to this web service, same origin,
so there is no CORS and no service ports exposed to the phone.
Chat goes to an agent, never directly to the brain.
"""
import json
import urllib.error
import urllib.request


def call_json(url, payload=None, timeout=30):
    """GET when payload is None, POST JSON otherwise. Returns (code, obj)."""
    if payload is None:
        request = urllib.request.Request(url)
    else:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json"},
        )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except Exception:
            return error.code, {"error": f"upstream HTTP {error.code}"}
    except Exception as error:
        return 502, {"error": f"upstream unreachable: {error}"}


def agents_status(config):
    return call_json(config["agents_url"].rstrip("/") + "/status")


def agent_chat(config, request):
    # Root is a per-chat switch. It is forwarded as a flag only;
    # it is not access to the operating system root user.
    payload = {
        "agent": request.get("agent", "adam"),
        "session": request.get("session", "default"),
        "text": request.get("text", ""),
        "root": bool(request.get("root", False)),
        "attachment": request.get("attachment"),
    }
    return call_json(
        config["agents_url"].rstrip("/") + "/chat", payload, timeout=300)


def model_memory(config):
    return call_json(config["model_manager_url"].rstrip("/") + "/memory")


def model_status(config):
    return call_json(config["model_manager_url"].rstrip("/") + "/status")


def agent_sessions(config, agent):
    return call_json(config["agents_url"].rstrip("/") +
                     f"/sessions?agent={agent}")


def agent_session(config, agent, session):
    return call_json(config["agents_url"].rstrip("/") +
                     f"/session?agent={agent}&session={session}")


def agent_session_delete(config, request):
    payload = {
        "agent": request.get("agent", "adam"),
        "session": request.get("session", ""),
    }
    return call_json(config["agents_url"].rstrip("/") + "/session/delete",
                     payload)


def engine_start(config, request):
    return call_json(config["model_manager_url"].rstrip("/") + "/start",
                     {"engine": request.get("engine", "")}, timeout=180)


def engine_stop(config, request):
    return call_json(config["model_manager_url"].rstrip("/") + "/stop",
                     {"engine": request.get("engine", "")}, timeout=180)
