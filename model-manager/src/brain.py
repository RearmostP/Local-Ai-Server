"""The brain: chat completions through whichever engine is loaded.

Agents ask the model manager for a brain. They never talk to an
engine directly, and they do not know which engine runs behind it.
"""
import json
import urllib.request


def loaded_engine(engines):
    engines.refresh()
    for name, state in engines.state.items():
        if state["state"] == "loaded" and name in ("basalt", "ollama"):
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
        return {"error": f"engine {name} failed: {error}"}

    try:
        message = result["choices"][0]["message"]
    except Exception:
        return {"error": "unexpected engine reply", "raw": result}
    return {"engine": name, "content": message.get("content") or "",
            "message": message}
