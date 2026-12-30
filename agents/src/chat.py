"""Chat through an agent, with a tool loop.

The agent builds the prompt from its hierarchy, sends it to the
brain through the model manager with tool definitions from the
tools service, executes the brain's tool calls through the tools
service, feeds results back, and repeats until the brain answers
or the round limit hits. Nobody talks to the brain directly, and
the agent itself never touches files or shell: the tools service
checks permissions and executes.
"""
import json
import os
import urllib.request

import attachments as attachments_lib
import tools_client
from prompt import build_prompt
from workspace import append_session, ensure_workspace, load_session

TOOL_GUIDANCE = (
    "You have tools. Use them when the task needs files, commands or "
    "current web information, instead of guessing. Prefer the narrow "
    "tool that matches: read_file, list_dir, edit_file, write_file, "
    "exec, web_search, web_fetch. After tool results, answer in the "
    "user's language."
)


def workspace_of(config, definition):
    if definition.get("memory_dir"):
        return definition["memory_dir"]
    return os.path.join(config["agents_dir"], definition["id"])


def ask_brain(config, definition, messages, tools):
    brain_url = config["model_manager_url"].rstrip("/") + "/chat"
    payload = json.dumps({
        "model": definition.get("model"),
        "messages": messages,
        "tools": tools,
    }).encode()
    request = urllib.request.Request(
        brain_url, data=payload,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.loads(response.read())





def chat(config, registry, agent_id, session_id, text, root=False,
         attachment=None):
    # Root is a per-chat switch from the interface. It flows to the
    # tools service with every tool call. It is not operating
    # system root access.
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}"}

    workspace = ensure_workspace(workspace_of(config, definition))

    # Save the attachment to disk first, so the path is in the message
    # and the agent can read the file with tools later.
    saved = attachments_lib.save_attachment(config, workspace, attachment)
    attach_part = attachments_lib.describe(attachment, saved)
    user_content = f"{text}\n{attach_part}".strip() if attach_part else text

    # Session stays plain text: no base64 in the jsonl history.
    append_session(workspace, session_id,
                    {"role": "user", "content": user_content})
    session = load_session(workspace, session_id)
    built = build_prompt(workspace, session)
    messages = built["messages"]

    # Vision: only the current (last) user message gets the image as a
    # content list. Old history stays text. Done after build_prompt so
    # layers and prompt building are untouched.
    vision = attachments_lib.vision_message(attachment, user_content)
    if vision:
        for index in range(len(messages) - 1, -1, -1):
            if messages[index].get("role") == "user":
                messages[index] = {"role": "user", "content": vision}
                break

    tools = tools_client.definitions(config, definition.get("tools", []))
    if tools:
        guidance = {"role": "system", "content": TOOL_GUIDANCE}
        messages = [guidance] + messages

    max_rounds = int(config.get("max_tool_rounds", 12))
    events = []
    reply = ""
    for round_no in range(max_rounds):
        last = round_no == max_rounds - 1
        if last and tools:
            messages.append({"role": "user", "content":
                "Stop using tools now. Write your final answer from "
                "everything you have already read."})
        try:
            result = ask_brain(config, definition, messages,
                               [] if last else tools)
        except Exception as error:
            return {"error": f"brain unreachable: {error}",
                    "layers": built["layers"], "tool_events": events}
        if result.get("error"):
            return {"error": result["error"], "layers": built["layers"],
                    "tool_events": events}

        message = result.get("message") or {}
        calls = message.get("tool_calls") or []
        if not calls:
            reply = result.get("content", "")
            break

        messages.append(message)
        for call in calls:
            name = call.get("function", {}).get("name", "")
            try:
                arguments = json.loads(
                    call.get("function", {}).get("arguments") or "{}")
            except json.JSONDecodeError:
                arguments = {}
            output = tools_client.call(config, agent_id, root, name, arguments)
            events.append({"tool": name, "arguments": arguments,
                           "root": bool(root),
                           "result_head": output[:200]})
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", name),
                "content": output,
            })

    append_session(workspace, session_id, {"role": "assistant", "content": reply})
    return {"agent": agent_id, "reply": reply, "layers": built["layers"],
            "root": root, "tool_events": events}
