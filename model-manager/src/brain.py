"""The brain: chat completions through whichever engine is loaded.

Agents ask the model manager for a brain. They never talk to an
engine directly, and they do not know which engine runs behind it.

Every chat may carry the browser's request_id. It is registered
here so POST /chat/cancel can close the HTTP connection to the
engine mid-generation; the engine sees its client vanish and
stops, instead of finishing an answer nobody is waiting for.
"""
import json

from cancellation import (CancelledError, CancellationRegistry,
                          cancellable_json_request,
                          cancellable_stream_request)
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


def no_brain_error(engines):
    """Why chat cannot run: engine on but model not loaded is
    a different fix (Load a model) than everything off."""
    engines.refresh()
    for name in ("basalt", "ollama"):
        state = engines.state.get(name) or {}
        if state.get("state") == "on":
            return (f"{name} is on but no model is loaded; "
                    "load a model from the engine settings")
    return "no brain loaded"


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
         timeout=300, temperature=None):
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
            return {"error": no_brain_error(engines)}
        if token is not None:
            token.raise_if_cancelled()

        url = (engines.definitions[name]["url"].rstrip("/") +
               "/v1/chat/completions")
        body = {
            "model": model or "default",
            "messages": messages,
            "stream": False,
        }
        if temperature is not None:
            body["temperature"] = temperature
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


def _merge_tool_call(calls, fragment):
    """Merge one streamed tool_calls fragment into the list.

    OpenAI-style streaming sends tool calls in pieces: the first
    fragment for an index carries id and function name, later
    fragments append to function.arguments. Basalt and Ollama
    both speak this shape on /v1/chat/completions.
    """
    if not isinstance(fragment, dict):
        return
    index = fragment.get("index")
    if not isinstance(index, int) or index < 0 or index > 63:
        index = len(calls)
    while len(calls) <= index:
        calls.append({"id": "", "type": "function",
                      "function": {"name": "", "arguments": ""}})
    call = calls[index]
    if fragment.get("id"):
        call["id"] = fragment["id"]
    if fragment.get("type"):
        call["type"] = fragment["type"]
    function = fragment.get("function") or {}
    if isinstance(function, dict):
        if function.get("name"):
            call["function"]["name"] += function["name"]
        if function.get("arguments"):
            call["function"]["arguments"] += function["arguments"]


def chat_stream(engines, messages, model=None, tools=None,
                request_id=None, timeout=300, emit=None,
                temperature=None):
    """Streaming brain chat: emit(event) per token as it lands.

    Events: {"type": "delta", "text": ...} for content pieces,
    then the return value carries the whole assembled message
    (content + tool_calls), same shape chat() returns, so the
    agents tool loop does not care which path produced it.
    A stop mid-stream returns cancelled with the partial content
    assembled so far: the words already shown to David are kept,
    not thrown away.
    """
    token = None
    if request_id:
        try:
            token = _cancellations.register(request_id)
        except ValueError:
            return {"error": "request_id already in flight",
                    "http_status": 409}
    content_parts = []
    calls = []
    name = None
    try:
        if token is not None:
            token.raise_if_cancelled()
        name = loaded_engine(engines)
        if not name:
            return {"error": no_brain_error(engines)}
        if token is not None:
            token.raise_if_cancelled()
        url = (engines.definitions[name]["url"].rstrip("/") +
               "/v1/chat/completions")
        body = {
            "model": model or "default",
            "messages": messages,
            "stream": True,
        }
        if temperature is not None:
            body["temperature"] = temperature
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        def on_line(line):
            text = line.decode("utf-8", "replace").strip()
            if not text.startswith("data:"):
                return
            data = text[5:].strip()
            if not data or data == "[DONE]":
                return
            try:
                chunk = json.loads(data)
            except ValueError:
                return
            choices = chunk.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                return
            delta = choices[0].get("delta") or {}
            if not isinstance(delta, dict):
                # Some engines send a whole message in one chunk.
                delta = choices[0].get("message") or {}
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                content_parts.append(piece)
                if emit is not None:
                    emit({"type": "delta", "text": piece})
            for fragment in delta.get("tool_calls") or []:
                _merge_tool_call(calls, fragment)

        try:
            status, error_body = cancellable_stream_request(
                "POST", url, payload=body,
                headers={"Content-Type": "application/json"},
                timeout=timeout, token=token, on_line=on_line)
        except CancelledError:
            return {"error": "cancelled", "cancelled": True,
                    "engine": name,
                    "content": "".join(content_parts)}
        except Exception as error:
            log_private(f"engine {name} stream failed", error)
            return {"error": f"engine {name} failed",
                    "content": "".join(content_parts)}
        if status != 200:
            log_private(f"engine {name} stream HTTP {status}",
                        error_body)
            return {"error": f"engine {name} failed",
                    "content": "".join(content_parts)}
        content = "".join(content_parts)
        message = {"role": "assistant", "content": content}
        real_calls = [c for c in calls
                      if c["function"]["name"]]
        if real_calls:
            for i, call in enumerate(real_calls):
                if not call["id"]:
                    call["id"] = f"call_{i}"
            message["tool_calls"] = real_calls
        return {"engine": name, "content": content,
                "message": message}
    except CancelledError:
        return {"error": "cancelled", "cancelled": True,
                "engine": name, "content": "".join(content_parts)}
    finally:
        _cancellations.unregister(token)
