"""Context reset on every transition.

David's rule: switching conversation, switching agent, or an
engine restart/switch clears the model's memory. There is no
server-side conversation cache to leak: the prompt is rebuilt
from disk every turn (personality.md + approved memory.md +
this conversation's chat.jsonl), and the engine receives the
full message list statelessly. A reset therefore drops every
in-memory cache this service holds (session titles, tool
definitions), asks the model manager to reset its side too,
and records the transition. The next turn provably starts
from disk only.
"""
import errors
import sessions
import tokens
import tools_client
from cancellation import cancellable_json_request

REASONS = ("conversation", "agent", "engine", "new-conversation",
           "manual")


def reset_context(config, agent_id="", session_id="", reason="manual"):
    if reason not in REASONS:
        reason = "manual"
    sessions.clear_title_index()
    tools_client.clear_definitions_cache()
    brain_reset = False
    headers = tokens.internal_headers(config)
    if headers is not None:
        headers["Content-Type"] = "application/json"
        try:
            status, data = cancellable_json_request(
                "POST",
                config["model_manager_url"].rstrip("/") + "/context/reset",
                payload={"reason": reason}, headers=headers, timeout=10)
            brain_reset = status == 200 and bool(data.get("reset"))
        except Exception as error:
            errors.log_private("brain context reset failed", error)
    errors.log_info(
        f"context reset reason={reason} agent={agent_id} "
        f"session={session_id} brain={brain_reset}")
    # Truthful result: local caches are always dropped, but
    # "reset" claims the whole transition only when the model
    # manager confirmed its side too. A brain that could not be
    # reached reports reset: false with local_reset: true,
    # instead of a blanket success.
    return {"reset": brain_reset, "local_reset": True,
            "reason": reason, "agent": agent_id,
            "session": session_id, "brain_reset": brain_reset,
            "rebuilt_from_disk": True}
