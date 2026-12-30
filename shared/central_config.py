"""Central config: three files, one place.

  config/system.json   ports, paths, agents, tools, limits
  config/engines.json  Basalt / Ollama address, commands, models
  config/secrets.json  internal / root / csrf tokens, mode 600,
                       never in git

Every service reads the same three files and takes what is its
own: only its own section of system.json is merged in, never
another service's, so a key in web/ cannot overwrite tools.
This is the single shared copy (repo shared/); each service's
src/central_config.py is a thin shim that finds and loads it.
It turns the files into the flat dict the rest of the service
already expects, so no other code knows the layout.

Where is config/? First match wins:
  1. explicit path argument: a directory, or system.json itself
  2. $AI_SYSTEM_CONFIG_DIR
  3. ../config next to the service (live server, repo checkout)
  4. ../../config (install layout: services/<name>/ under prefix)

Relative paths in system.json resolve against the system root,
the parent of config/. Absolute paths stay as they are, which is
how the live server points at /srv/ai/basalt and friends.

Legacy fallback: a per-service config.json (explicit file, or no
central config found) still loads, so old test configs keep
working. New installs never write one.
"""
import copy
import json
import os

DEFAULT_PORTS = {"model-manager": 18110, "agents": 18111,
                 "web": 18112, "tools": 18113}


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _resolve(root, path):
    if not path or not isinstance(path, str):
        return path
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(root, path))


def find_config_dir(service_dir, explicit=None):
    """Central config directory, or None for legacy mode."""
    if explicit:
        if os.path.isdir(explicit):
            return os.path.abspath(explicit)
        if os.path.basename(explicit) == "system.json":
            return os.path.dirname(os.path.abspath(explicit))
        return None  # explicit legacy per-service file
    env = os.environ.get("AI_SYSTEM_CONFIG_DIR")
    if env and os.path.isfile(os.path.join(env, "system.json")):
        return os.path.abspath(env)
    for candidate in (os.path.join(service_dir, "..", "config"),
                      os.path.join(service_dir, "..", "..", "config")):
        candidate = os.path.normpath(candidate)
        if os.path.isfile(os.path.join(candidate, "system.json")):
            return candidate
    return None


def _legacy(service_dir, explicit):
    path = explicit or os.path.join(service_dir, "config.json")
    config = _read_json(path)
    root = os.path.dirname(os.path.abspath(service_dir))
    config["_service_dir"] = service_dir
    config["_root_dir"] = root
    config["_config_path"] = os.path.abspath(path)
    secrets = os.path.join(root, "config", "secrets.json")
    if os.path.isfile(secrets):
        config["_secrets_file"] = secrets
    return config


def load_central(service, service_dir, explicit=None):
    """Flat config dict for one service, from the three files."""
    config_dir = find_config_dir(service_dir, explicit)
    if config_dir is None:
        return _legacy(service_dir, explicit)

    root = os.path.dirname(config_dir)
    system = _read_json(os.path.join(config_dir, "system.json"))
    engines_path = os.path.join(config_dir, "engines.json")
    engines_doc = (_read_json(engines_path)
                   if os.path.isfile(engines_path) else {})
    engines = copy.deepcopy(engines_doc.get("engines", engines_doc))

    ports = dict(DEFAULT_PORTS)
    ports.update(system.get("ports", {}))
    paths = {name: _resolve(root, value)
             for name, value in system.get("paths", {}).items()}
    workspace = paths.get("workspace", os.path.join(root, "workspace"))
    logs = paths.get("logs", os.path.join(root, "logs"))
    agents_home = paths.get(
        "agents_home", os.path.join(workspace, "agents"))
    conversations = paths.get(
        "conversations", os.path.join(workspace, "conversations"))

    def url(name):
        return f"http://127.0.0.1:{ports[name]}"

    agents = []
    for definition in system.get("agents", []):
        definition = copy.deepcopy(definition)
        if definition.get("memory_dir"):
            definition["memory_dir"] = _resolve(
                root, definition["memory_dir"])
        else:
            definition["memory_dir"] = os.path.join(
                agents_home, definition.get("id", "agent"))
        if definition.get("personality_file"):
            definition["personality_file"] = _resolve(
                root, definition["personality_file"])
        agents.append(definition)

    for name, engine in engines.items():
        if not isinstance(engine, dict):
            continue
        if engine.get("weights_dir"):
            engine["weights_dir"] = _resolve(root, engine["weights_dir"])
        # Engine logs live with their owner: logs/engines/.
        engine.setdefault(
            "start_log", os.path.join(logs, "engines", f"{name}.log"))

    tools = copy.deepcopy(system.get("tools", {}))
    allowed_dirs = [_resolve(root, d)
                    for d in tools.pop("allowed_dirs", [workspace])]

    config = {
        "port": ports[service],
        "agents_url": url("agents"),
        "model_manager_url": url("model-manager"),
        "tools_url": url("tools"),
        "agents_dir": agents_home,
        "agents": agents,
        "conversations_dir": conversations,
        "allowed_dirs": allowed_dirs,
        "engines": engines,
        "static_dir": service_dir,
        "log_file": os.path.join(logs, service, f"{service}.log.jsonl"),
        "_service_dir": service_dir,
        "_root_dir": root,
        "_config_dir": config_dir,
        "_secrets_file": os.path.join(config_dir, "secrets.json"),
        "_log_dir": os.path.join(logs, service),
        "_paths": paths,
    }
    # Only this service's own section: limits and switches, flat
    # as before. Other services' sections never merge in.
    section = {"agents": "agents_service", "web": "web"}.get(service)
    if section:
        config.update(copy.deepcopy(system.get(section, {})))
    elif service == "tools":
        config.update(tools)
    elif service == "model-manager":
        config.update(copy.deepcopy(system.get("model_manager", {})))
    config["default_agent"] = system.get("default_agent") or (
        agents[0]["id"] if agents else None)
    if service == "web":
        # Only web holds token values in memory (internal/root to
        # call upstream, csrf to inject). Other services read
        # secrets.json per check in tokens.py, never cache it.
        secrets = {}
        try:
            secrets = _read_json(config["_secrets_file"])
        except (OSError, ValueError):
            secrets = {}
        config["_internal_token"] = secrets.get("internal_token", "")
        config["_root_token"] = secrets.get("root_token", "")
        config["_csrf_token"] = secrets.get("csrf_token", "")
    return config
