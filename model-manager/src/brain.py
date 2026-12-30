"""The brain: chat completions through whichever engine is loaded.

Agents ask the model manager for a brain. They never talk to an
engine directly, and they do not know which engine runs behind it.
"""
import json
import urllib.request

from errors import log_private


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


def chat(engines, messages, model=None, tools=None):
    name = loaded_engine(engines)
    if not name:
        return {"error": "no brain loaded"}

    url = engines.definitions[name]["url"].rstrip("/") + "/v1/chat/completions"
    body = {
        "model": model or "default",
        "messages": messages,
        "stream": False,
    }
    if tools:
        # Native function calling. Basalt returns tool_calls in the
        # assistant message; the agents service executes them through
        # the tools service and feeds results back.
        body["tools"] = tools
        body["tool_choice"] = "auto"
    payload = json.dumps(body).encode()
    request = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            result = json.loads(response.read())
    except Exception as error:
        # Detail (URL, raw HTTP error) to the private log only.
        log_private(f"engine {name} chat failed", error)
        return {"error": f"engine {name} failed"}

    try:
        message = result["choices"][0]["message"]
    except Exception:
        return {"error": "unexpected engine reply"}  # no raw leak
    return {"engine": name, "content": message.get("content") or "",
            "message": message}
