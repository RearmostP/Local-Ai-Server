"""Agent definitions: every agent is a separate personality.

Definitions come from two places, merged:
  config/system.json   seed agents an install creates
  agents/<id>/agent.json   agents created later, on disk

The folder is the truth for a created agent: personality.md is
its role instructions, memory.md its approved long-term memory,
conversations/ its closed chat sandboxes, workspace/ its own
work area. Creating an agent writes that folder; no config edit
and no restart needed, the registry rescans on every lookup.

All agents may use all tools. What differs per agent is the
permission level, and there are two: normal, and root-capable
(the per-chat Root switch, only with a valid root token). Root
is a switch in a chat, never a separate agent and never the
operating system root user. The brain is interchangeable: no
agent names a model or an engine.
"""
import json
import os
import threading

from workspace import agent_home, ensure_agent, safe_id

ALL_TOOLS = ["*"]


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
        definition["tools"] = list(ALL_TOOLS)
        definition.pop("model", None)  # brain is interchangeable
        return definition

    def refresh(self):
        """Rescan seed config + agent folders on disk."""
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
                base = dict(definitions.get(entry.name, {}))
                base.update({
                    "id": entry.name,
                    "name": meta.get("name") or base.get("name")
                            or entry.name,
                    "root_capable": meta.get(
                        "root_capable", base.get("root_capable", False)),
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
                "tools": d["tools"],
            }
            for d in self.definitions.values()
        ]

    def get(self, agent_id):
        self.refresh()
        return self.definitions.get(agent_id)

    def create(self, agent_id, name, personality="", root_capable=False):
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
        if self.get(agent_id):
            return None, (f"agent already exists: {agent_id}", 409)
        if not self.agents_dir:
            return None, ("agents_dir not configured", 500)
        definition = self._normalize({
            "id": agent_id,
            "name": name.strip()[:80],
            "root_capable": bool(root_capable),
            "personality": personality,
            "home_dir": os.path.join(self.agents_dir, agent_id),
        })
        ensure_agent(definition["home_dir"], definition)
        self.refresh()
        return self.definitions[agent_id], None
