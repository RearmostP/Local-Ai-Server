"""Prompt hierarchy: what the agent sends to the brain, every time.

The model is only a brain. The agent owns memory and personality,
and builds the prompt from layers, each with importance and weight:

  1. personality   personality.md  weight 100, always, first
  2. long memory   memory.md       weight 60, approved only
  3. session       current chat    weight 40, last

Rebuilt from disk on every turn. No other conversation, agent
or engine state enters: a transition (chat, agent, engine)
starts from exactly these layers plus this chat's history.

The whole prompt fits a character budget (config
"prompt_budget_chars", roughly 4 chars per token). When it must
shrink, the oldest session messages drop first; the system layers
and the most recent messages stay. Only if the system layers alone
still overflow do they shrink, lowest weight first.

The budget is not only for the first prompt: the tool loop appends
tool results and assistant tool calls round after round, so chat.py
re-counts and re-truncates with enforce_budget before every brain
call, tool definitions included in the count.
"""
import json
import os

LAYERS = [
    ("personality", "personality.md", 100),
    ("memory", "memory.md", 60),
]

# ~200k chars is roughly 50k tokens: far under the brain's window,
# with room left for tool definitions and tool results.
DEFAULT_BUDGET_CHARS = 200_000
MESSAGE_OVERHEAD = 16  # role/framing per message, approx


def read_layer(workspace, relative_path):
    path = os.path.join(workspace, relative_path)
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _content_chars(content):
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        # Vision content: count the text parts; an image is a fixed
        # allowance, not its base64 length (image tokens are not
        # proportional to the encoded size).
        total = 0
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                total += len(str(part.get("text", "")))
            else:
                total += 1000
        return total
    if content is None:
        return 0
    return len(json.dumps(content, ensure_ascii=False))


def _message_chars(message):
    total = _content_chars(message.get("content", ""))
    if message.get("tool_calls"):
        total += len(json.dumps(message["tool_calls"],
                                ensure_ascii=False))
    return total + MESSAGE_OVERHEAD


def messages_chars(messages, extra_chars=0):
    """Approximate prompt size: messages plus extra (tool definitions)."""
    return extra_chars + sum(_message_chars(m) for m in messages)


def budget_from(config):
    """Configured prompt budget in chars, with a sane floor."""
    try:
        budget = int(config.get("prompt_budget_chars"))
    except (TypeError, ValueError, AttributeError):
        budget = DEFAULT_BUDGET_CHARS
    return max(budget, 1000)


def truncate_middle(text, limit):
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    marker = "\n[... נחתך ...]\n"
    if limit <= len(marker):
        return text[:limit]
    keep = limit - len(marker)
    head = keep // 2
    return text[:head] + marker + text[len(text) - (keep - head):]


def build_prompt(workspace, session_messages, budget_chars=None):
    """Assemble system prompt from layers, then the session.

    Returns messages, the layer names used, and how many oldest
    session messages were dropped to fit the budget.
    """
    budget = budget_from({"prompt_budget_chars": budget_chars})

    parts = []
    for name, relative_path, weight in LAYERS:
        text = read_layer(workspace, relative_path)
        if text:
            parts.append({"layer": name, "weight": weight, "text": text})

    session = [dict(m) for m in session_messages]
    # Per-message sizes computed once (tool_calls JSON included);
    # the total is then maintained incrementally. Re-dumping every
    # message after each drop made this O(n^2) on long sessions.
    sizes = [_message_chars(m) for m in session]
    total = sum(len(p["text"]) + 2 for p in parts) + sum(sizes)
    dropped = 0

    # Drop oldest session messages first; always keep the newest.
    # An offset instead of pop(0), which shifts the whole list.
    while len(session) - dropped > 1 and total > budget:
        total -= sizes[dropped]
        dropped += 1
    if dropped:
        session = session[dropped:]
        sizes = sizes[dropped:]

    # A single huge recent message: truncate it, keep head and tail.
    if session and total > budget:
        last = session[-1]
        if isinstance(last.get("content"), str):
            limit = max(0, len(last["content"]) - (total - budget))
            last["content"] = truncate_middle(last["content"], limit)
            new_size = _message_chars(last)
            total += new_size - sizes[-1]
            sizes[-1] = new_size

    # System layers alone still overflow: shrink lowest weight first.
    for part in sorted(parts, key=lambda p: p["weight"]):
        if total <= budget:
            break
        limit = max(0, len(part["text"]) - (total - budget))
        shrunk = truncate_middle(part["text"], limit)
        total -= len(part["text"]) - len(shrunk)
        part["text"] = shrunk
    parts = [p for p in parts if p["text"]]

    system = "\n\n".join(part["text"] for part in parts)
    messages = [{"role": "system", "content": system}] if system else []
    messages.extend(session)
    return {"messages": messages,
            "layers": [p["layer"] for p in parts],
            "dropped_messages": dropped}


def enforce_budget(messages, budget_chars, extra_chars=0):
    """Shrink messages until they plus extra_chars fit the budget.

    Called before every brain call in the tool loop, because tool
    results appended after build_prompt can push the prompt far
    past the budget build_prompt enforced. Returns (messages,
    truncated_count); the input list and dicts are not mutated.

    Nothing is dropped, so assistant tool_calls always stay paired
    with their tool results. Instead content is middle-truncated,
    oldest tool results first, then oldest session messages, then
    tool-call arguments, then system layers, and only as a last
    resort the newest user message.
    """
    budget = max(int(budget_chars), 1000)
    messages = [dict(m) for m in messages]
    truncated = 0
    # Sizes cached per message and the total kept incrementally:
    # overflow() is O(1) instead of re-dumping every tool_calls
    # payload on every shrink step of every phase.
    sizes = [_message_chars(m) for m in messages]
    total = extra_chars + sum(sizes)

    def overflow():
        return total - budget

    def recount(index):
        nonlocal total
        new_size = _message_chars(messages[index])
        total += new_size - sizes[index]
        sizes[index] = new_size

    def shrink(index, floor=200):
        """Truncate one message's text content toward the budget."""
        nonlocal truncated
        content = messages[index].get("content")
        if not isinstance(content, str) or len(content) <= floor:
            return False
        limit = max(floor, len(content) - overflow())
        if limit >= len(content):
            return False
        messages[index]["content"] = truncate_middle(content, limit)
        recount(index)
        truncated += 1
        return True

    if overflow() <= 0:
        return messages, 0

    last_user = max(
        (i for i, m in enumerate(messages) if m.get("role") == "user"),
        default=-1)
    phases = [
        # Oldest tool results are the least valuable and the bulkiest.
        [i for i, m in enumerate(messages) if m.get("role") == "tool"],
        # Old session messages, keeping the newest user message whole.
        [i for i, m in enumerate(messages)
         if m.get("role") in ("user", "assistant") and i != last_user],
        # System layers (guidance first, layers after: shrink layers
        # before guidance, so reverse order).
        [i for i in range(len(messages) - 1, -1, -1)
         if messages[i].get("role") == "system"],
        # Last resort: everything else, newest user included.
        list(range(len(messages))),
    ]
    def shrink_arguments():
        # Tool-call arguments already executed can be replaced by a
        # marker; the call/result pairing stays intact.
        nonlocal truncated
        for index, message in enumerate(messages):
            if overflow() <= 0:
                return
            calls = message.get("tool_calls") or []
            new_calls = []
            changed = False
            for call in calls:
                function = call.get("function") if isinstance(
                    call, dict) else None
                arguments = (function.get("arguments")
                             if isinstance(function, dict) else None)
                if (overflow() > 0 and isinstance(arguments, str)
                        and len(arguments) > 64):
                    function = dict(function)
                    function["arguments"] = '{"_truncated": true}'
                    call = dict(call)
                    call["function"] = function
                    changed = True
                    truncated += 1
                new_calls.append(call)
            if changed:
                message["tool_calls"] = new_calls
                recount(index)

    for phase_no, phase in enumerate(phases):
        for index in phase:
            if overflow() <= 0:
                return messages, truncated
            shrink(index)
        if phase_no == 1:
            shrink_arguments()
    # Absolute last resort: floors off, shrink anything left.
    for index in range(len(messages)):
        if overflow() <= 0:
            break
        shrink(index, floor=0)
    return messages, truncated
