"""Approved long-term memory: proposal first, David approves.

Automatic vector memory (David chose automatic, 2026-12-31)
lives in vector_memory.py beside this approved path; memory.md
entries are imported there so retrieval finds them too.

A conversation is a closed sandbox. The only thing that crosses
into later conversations of the same agent is memory.md, and
only entries David approved. Flow:

  1. propose: the brain summarizes one conversation into a short
     proposal. Nothing is written.
  2. David reads/edits the proposal in the interface.
  3. approve: the approved text is appended to memory.md.
     This endpoint is reachable from the browser only through
     the web service's CSRF gate, which is the approval boundary.
  4. A new conversation reads personality.md + memory.md +
     its own history, rebuilt from disk every turn.

The brain itself cannot write memory.md with tools without
root: tools are fenced to the conversation sandbox and the
agent workspace, and memory.md sits outside both.
"""
import os
from datetime import datetime, timezone

import errors
from workspace import agent_home, load_session, safe_session_id

MAX_PROPOSAL_CHARS = 20000
# Transcript cap for the summary prompt: well inside the prompt
# budget, so one long conversation cannot crowd out the
# instruction or overflow the brain's context on its own.
MAX_TRANSCRIPT_CHARS = 120_000
SUMMARY_INSTRUCTION = (
    "סכם את השיחה הבאה לזיכרון ארוך־טווח של האג'נט, בעברית, "
    "בקצרה ובנקודות: החלטות, עובדות והעדפות שכדאי לזכור "
    "בשיחות הבאות. בלי פרטים חד־פעמיים, בלי המצאות. "
    "החזר רק את הסיכום עצמו."
)


def propose(config, registry, agent_id, session_id, ask_brain):
    """Brain summary of one conversation; writes nothing."""
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    try:
        session_id = safe_session_id(session_id)
    except ValueError as error:
        return {"error": str(error), "http_status": 400}
    home = agent_home(config, definition)
    history = [m for m in load_session(home, session_id)
               if m.get("role") in ("user", "assistant")]
    if not history:
        return {"error": "conversation is empty", "http_status": 400}
    transcript = "\n\n".join(
        f"{m['role']}: {m['content']}" for m in history)
    messages = [
        {"role": "system", "content": SUMMARY_INSTRUCTION},
        {"role": "user", "content": transcript[:MAX_TRANSCRIPT_CHARS]},
    ]
    try:
        result = ask_brain(config, definition, messages, [],
                           timeout=300)
    except Exception as error:
        errors.log_private("memory proposal brain call failed", error)
        return {"error": "brain unavailable", "http_status": 502}
    if not isinstance(result, dict) or result.get("error"):
        return {"error": "brain unavailable", "http_status": 502}
    message = result.get("message") or {}
    proposal = result.get("content") or (
        message.get("content") if isinstance(message, dict) else "")
    if not isinstance(proposal, str) or not proposal.strip():
        return {"error": "brain returned an empty summary",
                "http_status": 502}
    return {"agent": agent_id, "session": session_id,
            "proposal": proposal.strip()[:MAX_PROPOSAL_CHARS],
            "written": False}


def approve(config, registry, agent_id, session_id, proposal):
    """Append David-approved text to memory.md. The only writer."""
    definition = registry.get(agent_id)
    if not definition:
        return {"error": f"unknown agent: {agent_id}",
                "http_status": 404}
    if not isinstance(proposal, str) or not proposal.strip():
        return {"error": "proposal must be text", "http_status": 400}
    if len(proposal) > MAX_PROPOSAL_CHARS:
        return {"error": "proposal too large", "http_status": 400}
    source = ""
    if session_id:
        try:
            source = f" · שיחה {safe_session_id(session_id)}"
        except ValueError as error:
            return {"error": str(error), "http_status": 400}
    home = agent_home(config, definition)
    os.makedirs(home, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    entry = f"\n## {stamp}{source}\n\n{proposal.strip()}\n"
    path = os.path.join(home, "memory.md")
    with open(path, "a", encoding="utf-8") as f:
        f.write(entry)
    errors.log_info(f"memory approved for {agent_id}{source}")
    return {"agent": agent_id, "written": True, "memory": "memory.md"}
