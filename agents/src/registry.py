"""Agent definitions.

An agent is a managed entity: an id, a personality file, the tools
it may use, its memory directory, and which model sits behind it.
Definitions live in config/system.json, not in code.

Root has two separate meanings, kept apart on purpose:
  root          an always-root agent (separate, marked, never the
                default, only when config says so explicitly)
  root_capable  this agent may use the per-chat Root switch when
                the request carries a valid root token. Adam is
                capable: the switch is how David grants root in a
                chat. An agent that is not capable can never get
                root, token or not.
"""


class Registry:
    def __init__(self, config):
        self.agents_dir = config.get("agents_dir")
        self.definitions = {}
        for definition in config.get("agents", []):
            self._add(definition)

    def _add(self, definition):
        agent_id = definition.get("id")
        if not agent_id:
            raise ValueError("agent definition without id")
        if agent_id in self.definitions:
            raise ValueError(f"duplicate agent id: {agent_id}")
        # Root is opt-in and explicit, never implied by a name.
        definition = dict(definition)
        definition["root"] = definition.get("root") is True
        # Always-root implies capable; otherwise config must say so.
        definition["root_capable"] = bool(
            definition["root"] or definition.get("root_capable") is True)
        definition.setdefault("tools", [])
        self.definitions[agent_id] = definition

    def list_agents(self):
        """Public view: who exists, root marked, tools named."""
        return [
            {
                "id": definition["id"],
                "name": definition.get("name", definition["id"]),
                "root": definition["root"],
                "root_capable": definition["root_capable"],
                "tools": definition["tools"],
                "model": definition.get("model"),
            }
            for definition in self.definitions.values()
        ]

    def get(self, agent_id):
        return self.definitions.get(agent_id)
