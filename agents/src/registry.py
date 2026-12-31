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
read_scope "sandbox", temperature None (engine default).
So editing config/system.json after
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
  temperature    optional number 0..2 sent to the brain on every
                 turn; missing/None keeps the engine default,
                 so other agents are unchanged. Code is 0.15:
                 determinism and syntax accuracy over creativity.
  read_scope     "sandbox" (conversation + own workspace) or,
                 readonly only, "system": read/list across the
                 system tree, sensitive paths excluded by the
                 tools service. That is the supported broad
                 review mode, no temporary Root needed.

The brain is interchangeable: no agent names a model or an
engine.

Management (create/edit/delete from the interface) writes the
same folder: agent.json (name + permissions), personality.md
and memory.md. Deleting an agent deletes its whole folder --
conversations, workspace, memory -- and records the id in
agents/.deleted-agents.json, so a deleted seed agent does not
resurrect from config/system.json on the next rescan, in the
tools service, or on reinstall (install.sh skips tombstoned
seeds). Creating an agent with a tombstoned id clears the
tombstone. The default agent and the last remaining agent
cannot be deleted.
"""
import json
import math
import os
import shutil
import tempfile
import threading

from workspace import agent_home, ensure_agent, safe_id

ALL_TOOLS = ["*"]
READONLY_TOOLS = ["read_file", "list_dir"]
TOOL_PROFILES = ("standard", "readonly")
READ_SCOPES = ("sandbox", "system")
DELETED_FILE = ".deleted-agents.json"
MAX_PERSONALITY_CHARS = 50000
MAX_MEMORY_CHARS = 200000
MAX_NAME_CHARS = 80


def _atomic_write(path, text):
    """Write text atomically: temp file in place, then replace."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_text(path, limit):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(limit + 1)[:limit]
    except OSError:
        return ""


def valid_temperature(value):
    """A usable temperature: a finite number in 0..2, not bool."""
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value) and 0 <= value <= 2)


def normalize_temperature(value):
    """Float temperature, or None for engine default/invalid."""
    return float(value) if valid_temperature(value) else None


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
        definition["temperature"] = normalize_temperature(
            definition.get("temperature"))
        # Automatic vector memory switch; missing means default
        # (on, except readonly agents -- see vector_memory).
        if not isinstance(definition.get("memory_auto"), bool):
            definition["memory_auto"] = None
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
        deleted = self._deleted_ids()
        definitions = {agent_id: definition
                       for agent_id, definition in self._seeds.items()
                       if agent_id not in deleted}
        if self.agents_dir and os.path.isdir(self.agents_dir):
            for entry in sorted(os.scandir(self.agents_dir),
                                key=lambda e: e.name):
                if not entry.is_dir():
                    continue
                try:
                    safe_id(entry.name, "agent")
                except ValueError:
                    continue
                if entry.name in deleted:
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
                            "read_scope", "temperature",
                            "memory_auto"):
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
                "temperature": d.get("temperature"),
                "memory_auto": d.get("memory_auto"),
                "tools": d["tools"],
                "default": d["id"] == self.config.get("default_agent"),
                "seed": d["id"] in self._seeds,
            }
            for d in self.definitions.values()
        ]

    def get(self, agent_id):
        self.refresh()
        return self.definitions.get(agent_id)

    # -- management: tombstones, templates, detail/update/delete --

    def _deleted_path(self):
        if not self.agents_dir:
            return None
        return os.path.join(self.agents_dir, DELETED_FILE)

    def _deleted_ids(self):
        path = self._deleted_path()
        if not path:
            return set()
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return set()
        if isinstance(data, dict):
            data = data.get("deleted", [])
        if not isinstance(data, list):
            return set()
        return {str(item) for item in data}

    def _write_deleted(self, deleted):
        path = self._deleted_path()
        if not path:
            raise OSError("agents_dir not configured")
        _atomic_write(path, json.dumps(
            {"deleted": sorted(deleted)}, ensure_ascii=False,
            indent=2) + "\n")

    def _templates_dir(self):
        configured = self.config.get("templates_dir")
        if configured:
            return configured
        # agents/src/registry.py -> agents/templates/
        return os.path.join(
            os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "templates")

    def templates(self):
        """Personality templates for the creation window.

        A template named like a seed agent also suggests that
        seed's permissions; any other template defaults to
        standard/sandbox without Root.
        """
        result = []
        folder = self._templates_dir()
        if not os.path.isdir(folder):
            return result
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
            if not entry.is_file() or not entry.name.endswith(".md"):
                continue
            template_id = entry.name[:-3]
            try:
                safe_id(template_id, "template")
            except ValueError:
                continue
            personality = _read_text(entry.path, MAX_PERSONALITY_CHARS)
            name = template_id
            for line in personality.splitlines():
                if line.startswith("# "):
                    name = line[2:].strip() or template_id
                    break
            seed = self._seeds.get(template_id, {})
            result.append({
                "id": template_id,
                "name": name,
                "personality": personality,
                "root_capable": bool(seed.get("root_capable")),
                "tool_profile": seed.get("tool_profile", "standard"),
                "read_scope": seed.get("read_scope", "sandbox"),
                "temperature": seed.get("temperature"),
            })
        return result

    def _validate_fields(self, name, personality, tool_profile,
                         read_scope, temperature=None):
        """Shared create/update validation. Returns error or None."""
        if not isinstance(name, str) or not name.strip():
            return ("name must be text", 400)
        if len(name.strip()) > MAX_NAME_CHARS:
            return ("name too long", 400)
        if not isinstance(personality, str):
            return ("personality must be text", 400)
        if len(personality) > MAX_PERSONALITY_CHARS:
            return ("personality too large", 400)
        if tool_profile not in TOOL_PROFILES:
            return ("unknown tool_profile", 400)
        if read_scope not in READ_SCOPES:
            return ("unknown read_scope", 400)
        if temperature is not None and \
                not valid_temperature(temperature):
            return ("temperature must be a number between 0 and 2",
                    400)
        if read_scope == "system" and tool_profile != "readonly":
            return ("read_scope system requires tool_profile readonly",
                    400)
        return None

    def _public(self, definition):
        return {
            "id": definition["id"],
            "name": definition.get("name", definition["id"]),
            "root": False,
            "root_capable": definition["root_capable"],
            "tool_profile": definition["tool_profile"],
            "read_scope": definition["read_scope"],
            "temperature": definition.get("temperature"),
            "memory_auto": definition.get("memory_auto"),
            "tools": definition["tools"],
            "default": definition["id"] ==
                       self.config.get("default_agent"),
            "seed": definition["id"] in self._seeds,
        }

    def detail(self, agent_id):
        """One agent with personality + memory, for the edit window."""
        try:
            agent_id = safe_id(agent_id, "agent")
        except ValueError as error:
            return None, (str(error), 400)
        definition = self.get(agent_id)
        if not definition:
            return None, ("unknown agent", 404)
        home = definition.get("home_dir") or os.path.join(
            self.agents_dir or "", agent_id)
        result = self._public(definition)
        result["personality"] = _read_text(
            os.path.join(home, "personality.md"),
            MAX_PERSONALITY_CHARS)
        result["memory"] = _read_text(
            os.path.join(home, "memory.md"), MAX_MEMORY_CHARS)
        return result, None

    def create(self, agent_id, name, personality="", root_capable=False,
               tool_profile="standard", read_scope="sandbox",
               template=None, temperature=None):
        """Create a fresh agent folder. Returns (definition, error).

        template names a personality template; it only fills an
        empty personality, explicit text always wins.
        """
        try:
            agent_id = safe_id(agent_id, "agent")
        except ValueError as error:
            return None, (str(error), 400)
        if template:
            match = [t for t in self.templates()
                     if t["id"] == template]
            if not match:
                return None, ("unknown template", 400)
            if not personality:
                personality = match[0]["personality"]
            if temperature is None:
                temperature = match[0].get("temperature")
        error = self._validate_fields(name, personality, tool_profile,
                                      read_scope, temperature)
        if error:
            return None, error
        if self.get(agent_id):
            return None, (f"agent already exists: {agent_id}", 409)
        if not self.agents_dir:
            return None, ("agents_dir not configured", 500)
        definition = self._normalize({
            "id": agent_id,
            "name": name.strip(),
            "root_capable": bool(root_capable),
            "tool_profile": tool_profile,
            "read_scope": read_scope,
            "temperature": normalize_temperature(temperature),
            "personality": personality,
            "home_dir": os.path.join(self.agents_dir, agent_id),
        })
        ensure_agent(definition["home_dir"], definition)
        # Recreating a deleted id clears its tombstone, so the
        # folder just written is visible again everywhere.
        deleted = self._deleted_ids()
        if agent_id in deleted:
            deleted.discard(agent_id)
            self._write_deleted(deleted)
        self.refresh()
        return self.definitions[agent_id], None

    def update(self, agent_id, name, personality, memory=None,
               root_capable=False, tool_profile="standard",
               read_scope="sandbox", temperature=None):
        """Edit an agent in place. Returns (detail, error).

        Writes agent.json (unknown keys preserved), personality.md
        and, when memory is not None, memory.md -- David editing
        memory in the interface is his approval, same as the
        summary-approval path. The id never changes: it is the
        folder name and every conversation path.
        """
        try:
            agent_id = safe_id(agent_id, "agent")
        except ValueError as error:
            return None, (str(error), 400)
        error = self._validate_fields(name, personality, tool_profile,
                                      read_scope, temperature)
        if error:
            return None, error
        if memory is not None:
            if not isinstance(memory, str):
                return None, ("memory must be text", 400)
            if len(memory) > MAX_MEMORY_CHARS:
                return None, ("memory too large", 400)
        definition = self.get(agent_id)
        if not definition:
            return None, ("unknown agent", 404)
        home = definition.get("home_dir") or os.path.join(
            self.agents_dir or "", agent_id)
        # A seed agent may have no folder yet (fresh install
        # before seeding ran): create the hierarchy first, with
        # the edited values, so nothing is overwritten after.
        ensure_agent(home, {
            "id": agent_id, "name": name.strip(),
            "root_capable": bool(root_capable),
            "tool_profile": tool_profile, "read_scope": read_scope,
            "temperature": normalize_temperature(temperature),
            "personality": personality,
        })
        meta = {}
        try:
            with open(os.path.join(home, "agent.json"),
                      encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        meta.update({
            "id": agent_id,
            "name": name.strip(),
            "root_capable": bool(root_capable),
            "tool_profile": tool_profile,
            "read_scope": read_scope,
            "temperature": normalize_temperature(temperature),
        })
        _atomic_write(os.path.join(home, "agent.json"),
                      json.dumps(meta, ensure_ascii=False, indent=2)
                      + "\n")
        _atomic_write(os.path.join(home, "personality.md"),
                      personality)
        if memory is not None:
            _atomic_write(os.path.join(home, "memory.md"), memory)
        self.refresh()
        return self.detail(agent_id)

    def set_memory_auto(self, agent_id, auto):
        """Flip one agent's automatic-memory switch in agent.json."""
        try:
            agent_id = safe_id(agent_id, "agent")
        except ValueError as error:
            return None, (str(error), 400)
        definition = self.get(agent_id)
        if not definition:
            return None, ("unknown agent", 404)
        home = definition.get("home_dir") or os.path.join(
            self.agents_dir or "", agent_id)
        ensure_agent(home, definition)
        meta = {}
        try:
            with open(os.path.join(home, "agent.json"),
                      encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        meta["id"] = agent_id
        meta["memory_auto"] = bool(auto)
        _atomic_write(os.path.join(home, "agent.json"),
                      json.dumps(meta, ensure_ascii=False, indent=2)
                      + "\n")
        self.refresh()
        return {"agent": agent_id, "auto": bool(auto)}, None

    def delete(self, agent_id):
        """Delete an agent and its whole folder.

        Refuses the default agent and the last remaining agent.
        The tombstone is written first, so even if removing the
        folder fails the agent stays gone from every list; the
        failure is reported, not hidden.
        """
        try:
            agent_id = safe_id(agent_id, "agent")
        except ValueError as error:
            return None, (str(error), 400)
        definition = self.get(agent_id)
        if not definition:
            return None, ("unknown agent", 404)
        if agent_id == self.config.get("default_agent"):
            return None, ("cannot delete the default agent", 409)
        if len(self.definitions) <= 1:
            return None, ("cannot delete the last agent", 409)
        if not self.agents_dir:
            return None, ("agents_dir not configured", 500)
        home = os.path.join(self.agents_dir, agent_id)
        # The folder must be a real child of agents_dir, never a
        # symlink out of it.
        if os.path.islink(home) or (
                os.path.dirname(os.path.realpath(home)) !=
                os.path.realpath(self.agents_dir)):
            return None, ("agent folder is not deletable", 500)
        deleted = self._deleted_ids()
        deleted.add(agent_id)
        self._write_deleted(deleted)
        try:
            if os.path.isdir(home):
                shutil.rmtree(home)
        except OSError:
            self.refresh()
            return None, ("agent removed from lists but its folder "
                          "could not be deleted", 500)
        self.refresh()
        return {"deleted": True, "id": agent_id}, None
