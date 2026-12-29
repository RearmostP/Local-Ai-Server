"""Agent definitions.

An agent is a managed entity: an id, a personality file, the tools
it may use, its memory directory, and which model sits behind it.
Definitions live in config.json, not in code.

The root agent is separate and marked. It has access to everything
on the computer, it is never the default, and it only exists when
the config says so explicitly.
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
        definition.setdefault("tools", [])
        self.definitions[agent_id] = definition

    def list_agents(self):
        """Public view: who exists, root marked, tools named."""
        return [
            {
                "id": definition["id"],
                "name": definition.get("name", definition["id"]),
                "root": definition["root"],
                "tools": definition["tools"],
                "model": definition.get("model"),
            }
            for definition in self.definitions.values()
        ]

    def get(self, agent_id):
        return self.definitions.get(agent_id)
