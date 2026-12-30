"""Agent definitions: every agent is a separate personality.

Definitions come from two places, merged:
  config/system.json   seed agents an install creates; the single
                       seed list (install.sh reads it from there,
                       it keeps no copy of its own)
  agents/<id>/agent.json   the agent's own folder on disk

Precedence, the same in this service and in the tools service:
a key present in agent.json wins over the seed definition, a key
missing from agent.json falls back to the seed, and with neither
the defaults are root_capable false, tool_profile "standard",
read_scope "sandbox". So editing config/system.json after
install does not change a key install already wrote into
agent.json -- edit agent.json (or delete the key there) to
change an existing agent. The fallback is also the migration
path: a folder created before tool_profile existed has no such
key, so the seed's profile applies without touching the folder.

The folder is the truth for a created agent: personality.md is
its role instructions, memory.md its approved long-term memory,
conversations/ its closed chat sandboxes, workspace/ its own
work area. Creating an agent writes that folder; no config edit
and no restart needed, the registry rescans on every lookup.

What differs per agent is permission, in three parts:
  root_capable   may use the per-chat Root switch (only with a
                 valid root token). Root is a switch in a chat,
                 never a separate agent and never the operating
                 system root user.
  tool_profile   "standard" (every tool) or "readonly"
                 (read_file/list_dir only). The tools service
                 enforces it per call; this registry passes the
                 matching tool list so the brain is only offered
                 tools it may actually use. Code Review is
                 readonly. An unknown profile fails closed:
                 the agent is offered no tools at all, and the
                 tools service refuses its calls.
  read_scope     "sandbox" (conversation + own workspace) or,
                 readonly only, "system": read/list across the
                 system tree, sensitive paths excluded by the
                 tools service. That is the supported broad
                 review mode, no temporary Root needed.

The brain is interchangeable: no agent names a model or an
engine.
"""
import json
import os
import threading

from workspace import agent_home, ensure_agent, safe_id

ALL_TOOLS = ["*"]
READONLY_TOOLS = ["read_file", "list_dir"]
TOOL_PROFILES = ("standard", "readonly")
READ_SCOPES = ("sandbox", "system")


def tools_for_profile(tool_profile):
    """Tool names offered to the brain for one profile.

    Unknown profile -> no tools (fail closed). The tools service
    enforces the same profile again on every call, so this list
    is presentation, not the security boundary.
    """
    if tool_profile == "standard":
        return list(ALL_TOOLS)
    if tool_profile == "readonly":
        return list(READONLY_TOOLS)
    return []


class Registry:
    def __init__(self, config):
        self.config = config
        self.agents_dir = config.get("agents_dir")
        self._seeds = {}
        for definition in config.get("agents", []):
            self._add_seed(definition)
        self._lock = threading.Lock()
        self.definitions = {}
        self.refresh()

    def _add_seed(self, definition):
        agent_id = definition.get("id")
        if not agent_id:
            raise ValueError("agent definition without id")
        safe_id(agent_id, "agent")
        if agent_id in self._seeds:
            raise ValueError(f"duplicate agent id: {agent_id}")
        self._seeds[agent_id] = self._normalize(definition)

    def _normalize(self, definition):
        definition = dict(definition)
        definition["root"] = False  # root is a switch, not an agent
        definition["root_capable"] = bool(
            definition.get("root_capable") is True)
        definition.setdefault("tool_profile", "standard")
        definition.setdefault("read_scope", "sandbox")
        definition["tools"] = tools_for_profile(
            definition["tool_profile"])
        definition.pop("model", None)  # brain is interchangeable
        return definition

    def refresh(self):
        """Rescan seed config + agent folders on disk.

        agent.json keys present win over the seed, missing keys
        fall back to it (module docstring). A folder whose
        agent.json does not parse keeps the seed definition here
        for listing, but the tools service fails closed on it,
        so no tool call runs on a guessed profile.
        """
        definitions = dict(self._seeds)
        if self.agents_dir and os.path.isdir(self.agents_dir):
            for entry in sorted(os.scandir(self.agents_dir),
                                key=lambda e: e.name):
                if not entry.is_dir():
                    continue
                try:
                    safe_id(entry.name, "agent")
                except ValueError:
                    continue
                meta = {}
                try:
                    with open(os.path.join(entry.path, "agent.json"),
                              encoding="utf-8") as f:
                        meta = json.load(f)
                except (OSError, ValueError):
                    meta = {}
                if not isinstance(meta, dict):
                    meta = {}
                seed = definitions.get(entry.name, {})
                base = dict(seed)
                for key in ("name", "root_capable", "tool_profile",
                            "read_scope"):
                    if key in meta:
                        base[key] = meta[key]
                base.update({
                    "id": entry.name,
                    "name": base.get("name") or seed.get("name")
                            or entry.name,
                    "home_dir": entry.path,
                })
                definitions[entry.name] = self._normalize(base)
        with self._lock:
            self.definitions = definitions
        return definitions

    def list_agents(self):
        self.refresh()
        return [
            {
                "id": d["id"],
                "name": d.get("name", d["id"]),
                "root": False,
                "root_capable": d["root_capable"],
                "tool_profile": d["tool_profile"],
                "read_scope": d["read_scope"],
                "tools": d["tools"],
            }
            for d in self.definitions.values()
        ]

    def get(self, agent_id):
        self.refresh()
        return self.definitions.get(agent_id)

    def create(self, agent_id, name, personality="", root_capable=False,
               tool_profile="standard", read_scope="sandbox"):
        """Create a fresh agent folder. Returns (definition, error)."""
        try:
            agent_id = safe_id(agent_id, "agent")
        except ValueError as error:
            return None, (str(error), 400)
        if not isinstance(name, str) or not name.strip():
            return None, ("name must be text", 400)
        if not isinstance(personality, str):
            return None, ("personality must be text", 400)
        if len(personality) > 50000:
            return None, ("personality too large", 400)
        if tool_profile not in TOOL_PROFILES:
            return None, ("unknown tool_profile", 400)
        if read_scope not in READ_SCOPES:
            return None, ("unknown read_scope", 400)
        if read_scope == "system" and tool_profile != "readonly":
            return None, (
                "read_scope system requires tool_profile readonly",
                400)
        if self.get(agent_id):
            return None, (f"agent already exists: {agent_id}", 409)
        if not self.agents_dir:
            return None, ("agents_dir not configured", 500)
        definition = self._normalize({
            "id": agent_id,
            "name": name.strip()[:80],
            "root_capable": bool(root_capable),
            "tool_profile": tool_profile,
            "read_scope": read_scope,
            "personality": personality,
            "home_dir": os.path.join(self.agents_dir, agent_id),
        })
        ensure_agent(definition["home_dir"], definition)
        self.refresh()
        return self.definitions[agent_id], None
