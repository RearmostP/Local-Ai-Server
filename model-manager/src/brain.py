"""The brain: chat completions through whichever engine is loaded.

Agents ask the model manager for a brain. They never talk to an
engine directly, and they do not know which engine runs behind it.

Every chat may carry the browser's request_id. It is registered
here so POST /chat/cancel can close the HTTP connection to the
engine mid-generation; the engine sees its client vanish and
stops, instead of finishing an answer nobody is waiting for.
"""
from cancellation import (CancelledError, CancellationRegistry,
                          cancellable_json_request)
from errors import log_private

# One registry for this process: /chat registers, /chat/cancel stops.
_cancellations = CancellationRegistry()


def loaded_engine(engines):
    engines.refresh()
    for name, state in engines.state.items():
        if state["state"] != "loaded" or name not in ("basalt", "ollama"):
            continue
        if state.get("local_only") is not True:
            # Exposed or unverifiable engine (fail closed):
            # refresh already scheduled its stop. Do not route
            # chat through it meanwhile.
            continue
        return name
    return None


def reset_context(engines, reason="manual"):
    """Clear model memory on a transition.

    Chat completions here are stateless: every request carries
    the full message list the agent rebuilt from disk, and no
    session or KV state is kept between requests by this
    service. A reset drops cancellation tombstones and refreshes
    engine state, so the next turn starts from the agent's
    prompt alone — conversation, agent and engine switches all
    pass through here.
    """
    _cancellations.clear_tombstones()
    engines.refresh()
    loaded = loaded_engine(engines)
    return {"reset": True, "reason": reason, "engine": loaded,
            "stateless": True}


def cancel_chat(request_id):
    """Stop one in-flight brain request by id.

    Returns (active_found, recorded); a cancellation recorded
    before the chat arrives still stops it when it registers.
    """
    return _cancellations.cancel(request_id)


def chat(engines, messages, model=None, tools=None, request_id=None,
         timeout=300):
    token = None
    if request_id:
        try:
            token = _cancellations.register(request_id)
        except ValueError:
            return {"error": "request_id already in flight",
                    "http_status": 409}
    try:
        if token is not None:
            token.raise_if_cancelled()
        name = loaded_engine(engines)
        if not name:
            return {"error": "no brain loaded"}
        if token is not None:
            token.raise_if_cancelled()

        url = (engines.definitions[name]["url"].rstrip("/") +
               "/v1/chat/completions")
        body = {
            "model": model or "default",
            "messages": messages,
            "stream": False,
        }
        if tools:
            # Native function calling. Basalt returns tool_calls in
            # the assistant message; the agents service executes
            # them through the tools service and feeds results back.
            body["tools"] = tools
            body["tool_choice"] = "auto"
        try:
            status, result = cancellable_json_request(
                "POST", url, payload=body,
                headers={"Content-Type": "application/json"},
                timeout=timeout, token=token)
        except CancelledError:
            return {"error": "cancelled", "cancelled": True,
                    "engine": name}
        except Exception as error:
            # Detail (URL, raw HTTP error) to the private log only.
            log_private(f"engine {name} chat failed", error)
            return {"error": f"engine {name} failed"}
        if status != 200:
            log_private(f"engine {name} chat HTTP {status}", result)
            return {"error": f"engine {name} failed"}

        try:
            message = result["choices"][0]["message"]
        except Exception:
            return {"error": "unexpected engine reply"}  # no raw leak
        return {"engine": name, "content": message.get("content") or "",
                "message": message}
    except CancelledError:
        return {"error": "cancelled", "cancelled": True}
    finally:
        _cancellations.unregister(token)
