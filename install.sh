#!/usr/bin/env bash
# Install the private AI system.
#
# What it does, in order:
#   1. Checks python3 and that the four service ports are usable.
#   2. Creates a dedicated system user (root runs only).
#   3. Copies the four services into services/ under the prefix.
#      Existing config, tokens and data are preserved, so
#      re-running is safe (idempotent).
#
# Layout under the dedicated user's home (~/ai-system/):
#   services/   model-manager, agents, tools, web, shared/ (code only)
#   workspace/  agents/<id>/ personality.md, memory.md (approved),
#               conversations/<session>/ closed sandbox, workspace/
#   data/       checkpoints/
#   logs/       by owner: model-manager/ agents/ tools/ web/ engines/
#   config/     system.json, engines.json, secrets.json (600)
#   engines/    basalt/, ollama/ (downloaded binaries, no models)
#   models/     basalt/, ollama/ (weights placeholder, not in git)
#   4. Creates workspace directories and the seed agents. The
#      seed list has one source: config/system.json "agents"
#      (the existing install's config when there is one, else
#      the repo template); this script keeps no copy of it.
#   5. Generates config/secrets.json (600) if missing, migrating
#      legacy token files when they exist. Then prompts (hidden
#      input) for a Tailscale auth key; Enter skips, and
#      TAILSCALE_AUTH_KEY in the environment is the
#      non-interactive alternative. The key is never printed.
#   6. Writes config/system.json and config/engines.json if
#      missing, with ports and paths for this install. On a
#      re-run, an explicit --port-base updates the ports in the
#      existing system.json (and explicit engine dirs/commands
#      update engines.json); without it, existing ports stay.
#      Secrets, tokens, agents, memory and data are preserved.
#      Engine commands point at engines/; brains/models manual.
#   7. Writes systemd units (system units as root, user units
#      otherwise), enables them so services return after reboot,
#      and starts them.
#
# Examples:
#   sudo ./install.sh                      # new disk, defaults
#   ./install.sh --dry-run                 # show, change nothing
#   ./install.sh --prefix /tmp/ai-test --port-base 19110 \
#       --systemd none --start-now         # throwaway test install
#   sudo ./install.sh --uninstall          # remove units, keep data
#   sudo ./install.sh --uninstall --purge --yes
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICES=(model-manager agents tools web tailnet)

# Defaults depend on who runs it: root gets a system install with a
# dedicated user; a normal user gets a home install for testing.
if [ "$(id -u)" -eq 0 ]; then
  PREFIX=""
  RUN_USER="private-ai"
  SYSTEMD_MODE="system"
else
  PREFIX=""
  RUN_USER="$(id -un)"
  SYSTEMD_MODE="user"
fi
PORT_BASE=18110
PORT_BASE_SET=0
BASALT_DIR_SET=0
OLLAMA_DIR_SET=0
DRY_RUN=0
UNINSTALL=0
PURGE=0
YES=0
START_NOW=0
NO_START=0
NO_ENGINES=0
WITH_RUST=0
SKIP_TAILSCALE_KEY=0
TAILSCALE_KEY_STATE="skipped"
BASALT_VERSION="${BASALT_VERSION:-v0.11.0}"
BASALT_DIR=""
OLLAMA_DIR=""
BASALT_START_CMD="${BASALT_START_CMD:-}"
BASALT_STOP_CMD="${BASALT_STOP_CMD:-}"
OLLAMA_START_CMD="${OLLAMA_START_CMD:-}"
OLLAMA_STOP_CMD="${OLLAMA_STOP_CMD:-}"
BASALT_START_CMD_SET=0; [ -n "$BASALT_START_CMD" ] && BASALT_START_CMD_SET=1
BASALT_STOP_CMD_SET=0; [ -n "$BASALT_STOP_CMD" ] && BASALT_STOP_CMD_SET=1
OLLAMA_START_CMD_SET=0; [ -n "$OLLAMA_START_CMD" ] && OLLAMA_START_CMD_SET=1
OLLAMA_STOP_CMD_SET=0; [ -n "$OLLAMA_STOP_CMD" ] && OLLAMA_STOP_CMD_SET=1

usage() {
  sed -n '2,42p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Options:
  --prefix DIR        Install directory
  --user NAME         Dedicated user (root runs only)
  --port-base N       First port; services use N, N+1, N+2, N+3
                      (model-manager, agents, web, tools).
                      Explicit: updates ports in existing config.
                      Omitted on re-run: existing ports are kept.
  --systemd MODE      system | user | none
  --start-now         Without systemd: start services in background
  --no-start          Install and enable, but do not start
  --no-engines        Skip downloading Basalt/Ollama binaries
  --with-rust         Install Rust system-wide via apt
                      (cargo + rustc; root runs only)
  --skip-tailscale-key
                      Do not prompt for a Tailscale auth key
                      (interactive prompt: Enter also skips;
                      non-interactive: set TAILSCALE_AUTH_KEY)
  --basalt-dir DIR    Basalt weights directory (placeholder path)
  --ollama-dir DIR    Ollama models directory (placeholder path)
  --dry-run           Print what would happen, change nothing
  --uninstall         Stop services, remove units, keep data
  --purge --yes       With --uninstall: also delete the prefix
  -h, --help          This help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) PREFIX="$2"; PREFIX_SET=1; shift 2 ;;
    --user) RUN_USER="$2"; shift 2 ;;
    --port-base) PORT_BASE="$2"; PORT_BASE_SET=1; shift 2 ;;
    --systemd) SYSTEMD_MODE="$2"; shift 2 ;;
    --start-now) START_NOW=1; shift ;;
    --no-start) NO_START=1; shift ;;
    --no-engines) NO_ENGINES=1; shift ;;
    --with-rust) WITH_RUST=1; shift ;;
    --skip-tailscale-key) SKIP_TAILSCALE_KEY=1; shift ;;
    --basalt-dir) BASALT_DIR="$2"; BASALT_DIR_SET=1; shift 2 ;;
    --ollama-dir) OLLAMA_DIR="$2"; OLLAMA_DIR_SET=1; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --purge) PURGE=1; shift ;;
    --yes) YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

PREFIX_SET="${PREFIX_SET:-0}"
if [ "$PREFIX_SET" -eq 0 ]; then
  if [ "$(id -u)" -eq 0 ]; then
    # Dedicated user's home, e.g. /home/private-ai/ai-system
    USER_HOME="$(getent passwd "$RUN_USER" 2>/dev/null | cut -d: -f6)"
    [ -n "$USER_HOME" ] || USER_HOME="/home/$RUN_USER"
    PREFIX="$USER_HOME/ai-system"
  else
    PREFIX="$HOME/ai-system"
  fi
fi
case "$SYSTEMD_MODE" in system|user|none) ;; *)
  echo "--systemd must be system, user or none" >&2; exit 2 ;;
esac
if [ "$SYSTEMD_MODE" = system ] && [ "$(id -u)" -ne 0 ]; then
  echo "system units need root; re-run with sudo or --systemd user" >&2
  exit 2
fi
PREFIX="$(mkdir -p "$(dirname "$PREFIX")" 2>/dev/null; cd "$(dirname "$PREFIX")" && pwd)/$(basename "$PREFIX")"
[ -n "$BASALT_DIR" ] || BASALT_DIR="$PREFIX/models/basalt"
[ -n "$OLLAMA_DIR" ] || OLLAMA_DIR="$PREFIX/models/ollama"
case "$PORT_BASE" in ''|*[!0-9]*)
  echo "--port-base must be a number" >&2; exit 2 ;;
esac
if [ "$PORT_BASE" -lt 1024 ] || [ "$PORT_BASE" -gt 65532 ]; then
  echo "--port-base must be between 1024 and 65532" >&2; exit 2
fi
# Re-run without explicit choices keeps the existing install's
# ports and engine weight dirs as the effective values, so port
# checks and the printed URLs describe what will actually run.
# Explicit --port-base/--basalt-dir/--ollama-dir win and are
# written back into the existing config by write_configs.
if [ -f "$PREFIX/config/system.json" ] || [ -f "$PREFIX/config/engines.json" ]; then
  _resolved="$(PREFIX="$PREFIX" PORT_BASE_SET="$PORT_BASE_SET" \
    BASALT_DIR_SET="$BASALT_DIR_SET" OLLAMA_DIR_SET="$OLLAMA_DIR_SET" \
    python3 - <<'PYEOF'
import json, os, shlex
prefix = os.environ["PREFIX"]
def load(name):
    try:
        with open(os.path.join(prefix, "config", name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
system = load("system.json")
engines = load("engines.json").get("engines", {})
out = {}
if os.environ["PORT_BASE_SET"] != "1":
    port = (system.get("ports") or {}).get("model-manager")
    if isinstance(port, int) and 1024 <= port <= 65532:
        out["PORT_BASE"] = str(port)
for env_name, engine in (("BASALT_DIR", "basalt"), ("OLLAMA_DIR", "ollama")):
    if os.environ[env_name + "_SET"] != "1":
        weights = (engines.get(engine) or {}).get("weights_dir")
        if isinstance(weights, str) and weights:
            if not os.path.isabs(weights):
                weights = os.path.join(prefix, weights)
            out[env_name] = weights
for key, value in out.items():
    print(f"{key}={shlex.quote(value)}")
PYEOF
)"
  [ -n "$_resolved" ] && eval "$_resolved"
  unset _resolved
fi

say() { printf '%s\n' "$*"; }
run() {
  if [ "$DRY_RUN" -eq 1 ]; then printf 'DRY-RUN: %s\n' "$*"; else "$@"; fi
}
unit_name() { echo "private-ai-$1.service"; }
unit_dir() {
  if [ "$SYSTEMD_MODE" = system ]; then echo /etc/systemd/system;
  else echo "$HOME/.config/systemd/user"; fi
}
systemctl_cmd() {
  if [ "$SYSTEMD_MODE" = system ]; then systemctl "$@";
  else systemctl --user "$@"; fi
}

# ---------------------------------------------------------------- checks
check_python() {
  command -v python3 >/dev/null || { echo "python3 not found" >&2; exit 1; }
  python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"python 3.10+ required, got {sys.version.split()[0]}")
print(f"python3 {sys.version.split()[0]} ok")
PY
}

install_rust() {
  # Optional system toolchain for code agents (RoleForge etc.).
  # apt packages, so cargo/rustc land in /usr/bin for every user,
  # including the dedicated service user inside the sandbox
  # (system dirs are bound read-only there).
  [ "$WITH_RUST" -eq 1 ] || return 0
  if command -v cargo >/dev/null && command -v rustc >/dev/null; then
    say "rust already installed: $(cargo --version)"
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    say "DRY-RUN: apt-get install -y cargo rustc"
    return 0
  fi
  if [ "$(id -u)" -ne 0 ]; then
    echo "--with-rust needs root (apt); re-run with sudo" >&2
    exit 1
  fi
  command -v apt-get >/dev/null || {
    echo "apt-get not found; install cargo/rustc manually" >&2; exit 1; }
  say "installing Rust system-wide via apt (cargo, rustc)"
  DEBIAN_FRONTEND=noninteractive apt-get install -y cargo rustc
  cargo --version
  rustc --version
}

check_ports() {
  # Bind first: a free port is free even if our own service is
  # still running on the old ports (explicit --port-base move).
  # An occupied port held by our own unit/pid file is fine on
  # re-run (it gets restarted); any other listener conflicts.
  local i port svc
  for i in 0 1 2 3; do
    port=$((PORT_BASE + i))
    case $i in
      0) svc=model-manager ;; 1) svc=agents ;;
      2) svc=web ;; 3) svc=tools ;;
    esac
    if python3 - "$port" <<'PYEOF'
import socket, sys
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    raise SystemExit(1)
finally:
    s.close()
PYEOF
    then
      say "port $port free"
      continue
    fi
    if [ "$SYSTEMD_MODE" != none ] && systemctl_cmd is-active --quiet "$(unit_name "$svc")" 2>/dev/null; then
      say "port $port: $(unit_name "$svc") already running, ok"
      continue
    fi
    if [ -f "$PREFIX/logs/$svc/service.pid" ] && kill -0 "$(cat "$PREFIX/logs/$svc/service.pid")" 2>/dev/null; then
      say "port $port: $svc already running from this prefix, ok"
      continue
    fi
    echo "port $port is already in use by something else" >&2
    echo "pick another --port-base or stop that process first" >&2
    exit 1
  done
}

# ---------------------------------------------------------------- uninstall
uninstall() {
  say "uninstalling from $PREFIX (systemd: $SYSTEMD_MODE)"
  if [ "$SYSTEMD_MODE" != none ]; then
    local svc
    for svc in web agents tools model-manager; do
      run systemctl_cmd disable --now "$(unit_name "$svc")" 2>/dev/null || true
      run rm -f "$(unit_dir)/$(unit_name "$svc")"
    done
    run systemctl_cmd daemon-reload || true
  fi
  # Background test installs keep pid files in logs/.
  local pidfile
  for pidfile in "$PREFIX"/logs/*/*.pid "$PREFIX"/logs/*.pid; do
    [ -e "$pidfile" ] || continue
    if kill -0 "$(cat "$pidfile")" 2>/dev/null; then
      say "stopping $pidfile pid $(cat "$pidfile")"
      run kill "$(cat "$pidfile")" || true
    fi
    run rm -f "$pidfile"
  done
  if [ "$PURGE" -eq 1 ]; then
    if [ "$YES" -ne 1 ]; then
      echo "--purge deletes $PREFIX; add --yes to confirm" >&2; exit 2
    fi
    case "$PREFIX" in /|/opt|/home|"$HOME")
      echo "refusing to purge $PREFIX" >&2; exit 2 ;;
    esac
    run rm -rf "$PREFIX"
    say "purged $PREFIX"
  else
    say "data, config and tokens kept in $PREFIX"
  fi
}

# ---------------------------------------------------------------- install
create_user() {
  if [ "$(id -u)" -ne 0 ]; then
    say "not root: running as $RUN_USER, no dedicated user created"
    return
  fi
  if id "$RUN_USER" >/dev/null 2>&1; then
    say "user $RUN_USER exists"
  else
    say "creating system user $RUN_USER"
    run useradd --system --home-dir "$(dirname "$PREFIX")" --create-home --shell /usr/sbin/nologin "$RUN_USER"
  fi
}

copy_services() {
  local svc
  # shared/central_config.py is the single copy every service loads.
  say "copying shared -> $PREFIX/services/shared"
  run mkdir -p "$PREFIX/services/shared"
  if [ "$DRY_RUN" -eq 0 ]; then
    (cd "$SCRIPT_DIR/shared" && tar cf - --exclude=__pycache__ --exclude='*.pyc' .) \
      | (cd "$PREFIX/services/shared" && tar xf -)
  fi
  for svc in "${SERVICES[@]}"; do
    [ -d "$SCRIPT_DIR/$svc" ] || { echo "missing $SCRIPT_DIR/$svc" >&2; exit 1; }
    say "copying $svc -> $PREFIX/services/$svc"
    run mkdir -p "$PREFIX/services/$svc"
    if [ "$DRY_RUN" -eq 0 ]; then
      # Code only: central config is generated/preserved separately,
      # caches and reference images do not belong in an install.
      (cd "$SCRIPT_DIR/$svc" && tar cf - \
        --exclude=__pycache__ --exclude='*.pyc' \
        --exclude=config.json --exclude=reference --exclude='*.bak*' .) \
        | (cd "$PREFIX/services/$svc" && tar xf -)
    fi
  done
}

create_directories() {
  local dir
  for dir in services workspace workspace/agents \
             data data/checkpoints data/tailnet \
             logs logs/model-manager logs/agents logs/tools logs/web logs/tailnet \
             logs/engines config engines engines/basalt engines/ollama \
             models models/basalt models/ollama; do
    run mkdir -p "$PREFIX/$dir"
  done
  # Seed agents come from config/system.json "agents" -- the
  # single source of the seed list. An existing install's config
  # wins (write_configs merges into it, preserving agents);
  # reads the repo template that write_configs will copy in.
  # Each seed is a separate personality with its own folder:
  # personality.md copied from agents/templates/<id>.md when the
  # template exists, memory.md and agent.json (id, name,
  # root_capable, tool_profile, read_scope, temperature) created only if
  # missing. An install never overwrites personality or memory,
  # and never rewrites an existing agent.json: a key already
  # there wins over the seed (see agents/src/registry.py), a
  # missing key falls back to the seed definition.
  PREFIX="$PREFIX" SOURCE_DIR="$SCRIPT_DIR" DRY_RUN="$DRY_RUN" \
    python3 - <<'PYEOF'
import json, os, re, sys
prefix = os.environ["PREFIX"]
source = os.environ["SOURCE_DIR"]
dry_run = os.environ["DRY_RUN"] == "1"

installed_config = os.path.join(prefix, "config", "system.json")
config_path = installed_config if os.path.isfile(installed_config) \
    else os.path.join(source, "config", "system.json")
try:
    with open(config_path, encoding="utf-8") as f:
        system = json.load(f)
except (OSError, ValueError) as error:
    sys.exit(f"seed agents: cannot read {config_path}: {error}")
seeds = system.get("agents")
if not isinstance(seeds, list):
    sys.exit(f"seed agents: {config_path} has no agents list")

paths = system.get("paths") or {}
agents_home = paths.get("agents_home") or os.path.join(
    "workspace", "agents")
if not os.path.isabs(agents_home):
    agents_home = os.path.join(prefix, agents_home)

# Agents David deleted from the interface stay deleted on
# reinstall: the tombstone in agents_home hides seed agents.
deleted = set()
tombstone = os.path.join(agents_home, ".deleted-agents.json")
try:
    with open(tombstone, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("deleted", [])
    if isinstance(data, list):
        deleted = {str(item) for item in data}
except (OSError, ValueError):
    deleted = set()

seen = set()
for definition in seeds:
    if not isinstance(definition, dict):
        sys.exit("seed agents: every agents entry must be an object")
    agent_id = definition.get("id")
    if not isinstance(agent_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]+", agent_id):
        sys.exit(f"seed agents: invalid agent id {agent_id!r}")
    if agent_id in seen:
        sys.exit(f"seed agents: duplicate agent id {agent_id}")
    seen.add(agent_id)
    if agent_id in deleted:
        print(f"seed agent {agent_id}: deleted by user, skipping")
        continue
    name = definition.get("name") or agent_id
    root_capable = definition.get("root_capable", False)
    tool_profile = definition.get("tool_profile", "standard")
    read_scope = definition.get("read_scope", "sandbox")
    temperature = definition.get("temperature")
    if not isinstance(root_capable, bool):
        sys.exit(f"seed agent {agent_id}: root_capable must be "
                 "true or false")
    if tool_profile not in ("standard", "readonly"):
        sys.exit(f"seed agent {agent_id}: unknown tool_profile "
                 f"{tool_profile!r}")
    if read_scope not in ("sandbox", "system"):
        sys.exit(f"seed agent {agent_id}: unknown read_scope "
                 f"{read_scope!r}")
    if temperature is not None and (
            not isinstance(temperature, (int, float))
            or isinstance(temperature, bool)
            or not 0 <= temperature <= 2):
        sys.exit(f"seed agent {agent_id}: temperature must be "
                 "a number between 0 and 2")
    if read_scope == "system" and tool_profile != "readonly":
        sys.exit(f"seed agent {agent_id}: read_scope system "
                 "requires tool_profile readonly")
    home = definition.get("home_dir") or os.path.join(
        agents_home, agent_id)
    if not os.path.isabs(home):
        home = os.path.join(prefix, home)
    label = f"seed agent {agent_id} ({tool_profile}/{read_scope})"
    if dry_run:
        print(f"DRY-RUN: {label}: create missing files in {home}")
        continue
    print(f"{label}: {home}")
    os.makedirs(os.path.join(home, "conversations"), exist_ok=True)
    os.makedirs(os.path.join(home, "workspace"), exist_ok=True)
    personality = os.path.join(home, "personality.md")
    if not os.path.exists(personality):
        template = os.path.join(source, "agents", "templates",
                                agent_id + ".md")
        text = ""
        if os.path.exists(template):
            with open(template, encoding="utf-8") as f:
                text = f.read()
        with open(personality, "w", encoding="utf-8") as f:
            f.write(text or "# " + name + chr(10))
    memory = os.path.join(home, "memory.md")
    if not os.path.exists(memory):
        with open(memory, "w", encoding="utf-8") as f:
            f.write("# זיכרון מאושר" + chr(10) + chr(10))
    meta = os.path.join(home, "agent.json")
    if not os.path.exists(meta):
        with open(meta, "w", encoding="utf-8") as f:
            json.dump({"id": agent_id, "name": name,
                       "root_capable": root_capable,
                       "tool_profile": tool_profile,
                       "read_scope": read_scope,
                       "temperature": temperature},
                      f, ensure_ascii=False, indent=2)
            f.write(chr(10))
PYEOF
}

create_secrets() {
  # One secrets file, mode 600, never in git. Legacy token files
  # from an older install are migrated, values preserved.
  if [ -s "$PREFIX/config/secrets.json" ]; then
    say "config/secrets.json exists, keeping it"
  elif [ "$DRY_RUN" -eq 1 ]; then
    say "DRY-RUN: generate config/secrets.json (600)"
  else
    say "generating config/secrets.json"
    PREFIX="$PREFIX" python3 - <<'PYEOF'
import json, os, secrets
prefix = os.environ["PREFIX"]
values = {}
for key, legacy in (("internal_token", ".internal-token"),
                    ("root_token", ".root-token"),
                    ("csrf_token", ".csrf-token")):
    for candidate in (os.path.join(prefix, "config", legacy),
                      os.path.join(prefix, legacy)):
        try:
            with open(candidate, encoding="utf-8") as f:
                values[key] = f.read().strip()
            if values[key]:
                break
        except OSError:
            pass
    values.setdefault(key, secrets.token_hex(32))
path = os.path.join(prefix, "config", "secrets.json")
with open(path, "w", encoding="utf-8") as f:
    json.dump(values, f, indent=2)
    f.write(chr(10))
PYEOF
  fi
  run chmod 600 "$PREFIX/config/secrets.json"
}

prompt_tailscale_auth_key() {
  # One-time tailnet join key. Sources, in order:
  #   1. --skip-tailscale-key: never prompt, keep whatever exists.
  #   2. TAILSCALE_AUTH_KEY env var: non-interactive installs.
  #   3. Existing non-empty key in secrets.json: keep, no prompt.
  #   4. Interactive hidden prompt; Enter skips.
  # The key is passed to python via the environment (never argv,
  # which is visible in ps) and is never printed.
  local secrets_file="$PREFIX/config/secrets.json"
  if [ "$SKIP_TAILSCALE_KEY" -eq 1 ]; then
    say "Tailscale auth key: skipped (--skip-tailscale-key)"
    return
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ -n "${TAILSCALE_AUTH_KEY:-}" ]; then
      say "DRY-RUN: write Tailscale auth key from TAILSCALE_AUTH_KEY to config/secrets.json (600)"
    else
      say "DRY-RUN: prompt for Tailscale auth key (hidden input, Enter skips)"
    fi
    TAILSCALE_KEY_STATE="dry-run"
    return
  fi

  local key="${TAILSCALE_AUTH_KEY:-}"
  if [ -z "$key" ] && [ -s "$secrets_file" ]; then
    # Keep an existing key without prompting again on re-run.
    if SECRETS_FILE="$secrets_file" python3 - <<'PYEOF'
import json, os, sys
try:
    with open(os.environ["SECRETS_FILE"], encoding="utf-8") as f:
        values = json.load(f)
except (OSError, ValueError):
    sys.exit(1)
sys.exit(0 if str(values.get("tailscale_auth_key") or "").strip() else 1)
PYEOF
    then
      say "Tailscale auth key: already in config/secrets.json, keeping it"
      TAILSCALE_KEY_STATE="existing"
      return
    fi
  fi

  if [ -z "$key" ]; then
    if [ -t 0 ]; then
      say "Tailnet (local tsnet process, no system Tailscale) needs a"
      say "one-time auth key: Tailscale admin -> Settings -> Keys."
      # -s: hidden input, the key does not echo to the terminal.
      read -r -s -p "Tailscale auth key (Enter to skip): " key || key=""
      printf '\n'
    else
      say "Tailscale auth key: no terminal and no TAILSCALE_AUTH_KEY, skipping"
      return
    fi
  fi
  # Trim surrounding whitespace from a pasted key.
  key="$(printf '%s' "$key" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
  if [ -z "$key" ]; then
    say "Tailscale auth key: skipped"
    return
  fi
  case "$key" in
    tskey-*) ;;
    *) say "warning: key does not start with tskey-, saving it anyway" ;;
  esac

  SECRETS_FILE="$secrets_file" TAILSCALE_AUTH_KEY_VALUE="$key" python3 - <<'PYEOF'
import json, os, tempfile
path = os.environ["SECRETS_FILE"]
values = {}
if os.path.exists(path):
    with open(path, encoding="utf-8") as f:
        values = json.load(f)
values["tailscale_auth_key"] = os.environ["TAILSCALE_AUTH_KEY_VALUE"]
# Atomic replace in the same directory, mode 600 from the start,
# so the key is never briefly world-readable.
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".secrets-")
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(values, f, indent=2)
        f.write(chr(10))
    os.replace(tmp, path)
except BaseException:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    raise
PYEOF
  unset key
  chmod 600 "$secrets_file"
  say "Tailscale auth key saved to config/secrets.json (600)"
  TAILSCALE_KEY_STATE="saved"
}

write_configs() {
  # Central three files. Missing system.json/engines.json are
  # written from the repo templates with this install's ports
  # and paths. Existing files are merged, never replaced:
  #   - explicit --port-base updates system.json "ports"
  #     (without it, existing ports are kept exactly);
  #   - explicit --basalt-dir/--ollama-dir update weights_dir;
  #   - explicit BASALT_*/OLLAMA_*_CMD env vars update the
  #     matching start_cmd/stop_cmd (generated engine commands
  #     only fill fields that are still empty);
  #   - everything else (agents, tools, limits, notes, custom
  #     keys) and secrets.json/data/memory stay untouched.
  # Writes are atomic and happen only when something changed,
  # so a plain re-run leaves both files byte-identical.
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ "$PORT_BASE_SET" -eq 1 ]; then
      say "DRY-RUN: write missing config, update existing ports to $PORT_BASE-$((PORT_BASE + 3)) and explicit engine paths/commands"
    else
      say "DRY-RUN: write missing config/system.json and config/engines.json, keep existing ports"
    fi
    return
  fi
  # Engine commands point at downloaded binaries. Basalt model file
  # is manual: start_cmd expects the first .basalt in models/basalt.
  # --lazy: turning the engine on loads no model; Load is explicit.
  if [ "$NO_ENGINES" -eq 0 ]; then
    [ -n "$BASALT_START_CMD" ] || BASALT_START_CMD="cd $PREFIX/engines/basalt && LD_LIBRARY_PATH=$PREFIX/engines/basalt/.venv/lib/python3.14/site-packages/nvidia/cu13/lib bin/basalt serve --model $BASALT_DIR/model.basalt --lazy --host 127.0.0.1 --port 18106 --ple-io direct --ram-reserve-mib 4096 --max-context 524288 --max-running 1 --vision"
    [ -n "$BASALT_STOP_CMD" ] || BASALT_STOP_CMD="pkill -f 'bin/basalt serve' || true"
    [ -n "$OLLAMA_START_CMD" ] || OLLAMA_START_CMD="OLLAMA_HOST=127.0.0.1:11434 OLLAMA_MODELS=$OLLAMA_DIR $PREFIX/engines/ollama/bin/ollama serve"
    [ -n "$OLLAMA_STOP_CMD" ] || OLLAMA_STOP_CMD="pkill -f 'ollama serve' || true"
  fi
  PREFIX="$PREFIX" PORT_BASE="$PORT_BASE" PORT_BASE_SET="$PORT_BASE_SET" \
  BASALT_DIR="$BASALT_DIR" OLLAMA_DIR="$OLLAMA_DIR" \
  BASALT_DIR_SET="$BASALT_DIR_SET" OLLAMA_DIR_SET="$OLLAMA_DIR_SET" \
  BASALT_START_CMD="$BASALT_START_CMD" BASALT_STOP_CMD="$BASALT_STOP_CMD" \
  OLLAMA_START_CMD="$OLLAMA_START_CMD" OLLAMA_STOP_CMD="$OLLAMA_STOP_CMD" \
  BASALT_START_CMD_SET="$BASALT_START_CMD_SET" \
  BASALT_STOP_CMD_SET="$BASALT_STOP_CMD_SET" \
  OLLAMA_START_CMD_SET="$OLLAMA_START_CMD_SET" \
  OLLAMA_STOP_CMD_SET="$OLLAMA_STOP_CMD_SET" \
  NO_ENGINES="$NO_ENGINES" \
  SOURCE_DIR="$SCRIPT_DIR" python3 - <<'PYEOF'
import copy, json, os, stat, tempfile

prefix = os.environ["PREFIX"]
base = int(os.environ["PORT_BASE"])
config_dir = os.path.join(prefix, "config")

def flag(name):
    return os.environ.get(name) == "1"

def load_template(name):
    with open(os.path.join(os.environ["SOURCE_DIR"], "config", name),
              encoding="utf-8") as f:
        return json.load(f)

def load_existing(name):
    path = os.path.join(config_dir, name)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)

def save(name, doc, existed):
    """Atomic write, preserving the existing file mode."""
    path = os.path.join(config_dir, name)
    mode = 0o644
    if existed:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    fd, tmp = tempfile.mkstemp(dir=config_dir, prefix=".config-")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write(chr(10))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

def merge(name, build):
    """build(existing_or_template, is_new) mutates and returns doc."""
    existing = load_existing(name)
    is_new = existing is None
    doc = load_template(name) if is_new else existing
    before = copy.deepcopy(doc)
    build(doc, is_new)
    if is_new:
        save(name, doc, existed=False)
        print(f"wrote config/{name}")
    elif doc != before:
        save(name, doc, existed=True)
        print(f"updated config/{name} (existing settings preserved)")
    else:
        print(f"config/{name} exists, keeping it")

def build_system(system, is_new):
    # Paths stay relative to the prefix (system root). Seed agents
    # come from the template/existing "agents" list (the single
    # source create_directories already read). Root is a per-chat
    # switch, not an agent. No agent names a model: the brain is
    # interchangeable. Only the ports move, and only when the
    # caller explicitly asked with --port-base (or on first write).
    if is_new or flag("PORT_BASE_SET"):
        system["ports"] = {"model-manager": base, "agents": base + 1,
                           "web": base + 2, "tools": base + 3}

merge("system.json", build_system)

def build_engines(doc, is_new):
    engines = doc.setdefault("engines", {})
    generated = not flag("NO_ENGINES")
    for engine, dir_env, dir_set in (
            ("basalt", "BASALT_DIR", "BASALT_DIR_SET"),
            ("ollama", "OLLAMA_DIR", "OLLAMA_DIR_SET")):
        entry = engines.setdefault(engine, {})
        if is_new or flag(dir_set):
            entry["weights_dir"] = os.environ[dir_env]
        for field, cmd_env in (("start_cmd", engine.upper() + "_START_CMD"),
                               ("stop_cmd", engine.upper() + "_STOP_CMD")):
            if is_new or flag(cmd_env + "_SET"):
                entry[field] = os.environ[cmd_env]
            elif generated and not entry.get(field):
                # Downloaded engines: fill a still-empty command,
                # never overwrite a command the user configured.
                entry[field] = os.environ[cmd_env]

merge("engines.json", build_engines)
PYEOF
}

download_engines() {
  # Binaries only, into engines/. Brains/models are manual (David).
  # Basalt pinned v0.11.0, jesdga95/basalt release archive.
  # Ollama official linux amd64 tarball. No system install.
  if [ "$NO_ENGINES" -eq 1 ]; then say "engines skipped (--no-engines)"; return; fi
  if [ "$DRY_RUN" -eq 1 ]; then
    say "DRY-RUN: download Basalt $BASALT_VERSION -> $PREFIX/engines/basalt"
    say "DRY-RUN: download Ollama -> $PREFIX/engines/ollama"
    return
  fi
  command -v curl >/dev/null || { echo "curl required for engines" >&2; exit 1; }
  if [ -x "$PREFIX/engines/basalt/bin/basalt" ]; then
    say "Basalt already in engines/basalt, keeping"
  else
    say "downloading Basalt $BASALT_VERSION"
    mkdir -p "$PREFIX/engines/basalt"
    curl -fL -o "$PREFIX/engines/basalt.tar.gz" \
      "https://github.com/jesdga95/basalt/releases/download/$BASALT_VERSION/basalt-$BASALT_VERSION-linux-x64.tar.gz"
    tar -xzf "$PREFIX/engines/basalt.tar.gz" -C "$PREFIX/engines/basalt" --strip-components=1
    rm -f "$PREFIX/engines/basalt.tar.gz"
    say "Basalt binary ready; Python env (uv sync + cuBLAS) still manual if doctor asks"
  fi
  if [ -x "$PREFIX/engines/ollama/bin/ollama" ]; then
    say "Ollama already in engines/ollama, keeping"
  else
    say "downloading Ollama"
    mkdir -p "$PREFIX/engines/ollama"
    curl -fL -o "$PREFIX/engines/ollama.tgz" \
      "https://ollama.com/download/ollama-linux-amd64.tgz"
    tar -xzf "$PREFIX/engines/ollama.tgz" -C "$PREFIX/engines/ollama"
    rm -f "$PREFIX/engines/ollama.tgz"
  fi
}

install_venv() {
  # RoleForge from PyPI in a local venv: embedded tsnet helper,
  # no system Tailscale install. Brains/models stay manual.
  if [ "$DRY_RUN" -eq 1 ]; then say "DRY-RUN: venv + pip install roleforge-core"; return; fi
  if [ ! -x "$PREFIX/venv/bin/python" ]; then
    say "creating venv and installing roleforge-core"
    python3 -m venv "$PREFIX/venv"
  fi
  # fastembed: CPU ONNX embeddings for automatic vector memory
  # (paraphrase-multilingual-MiniLM-L12-v2, model cached under data/memory).
  "$PREFIX/venv/bin/pip" install -q --upgrade roleforge-core fastembed
  "$PREFIX/venv/bin/python" -c "import roleforge; print('roleforge ok')"
  "$PREFIX/venv/bin/python" -c "import fastembed; print('fastembed ok')"
}

install_qdrant() {
  # Automatic vector memory store: Qdrant in Docker beside the
  # system, localhost only, data under data/memory/qdrant.
  # No Docker -> memory stays soft-off (chat works, memory.md
  # only); say so instead of failing the install.
  if [ "$DRY_RUN" -eq 1 ]; then say "DRY-RUN: qdrant docker compose"; return; fi
  run mkdir -p "$PREFIX/data/memory/qdrant"
  cat > "$PREFIX/data/memory/docker-compose.yml" <<COMPOSE
services:
  qdrant:
    image: qdrant/qdrant:latest
    container_name: private-ai-qdrant
    restart: unless-stopped
    ports:
      - "127.0.0.1:6333:6333"
    volumes:
      - ./qdrant:/qdrant/storage
COMPOSE
  if command -v docker >/dev/null 2>&1; then
    (cd "$PREFIX/data/memory" && docker compose up -d) || \
      say "qdrant did not start; vector memory stays off until docker works"
  else
    say "docker not found; vector memory off until Qdrant runs on 127.0.0.1:6333"
  fi
}

write_units() {
  [ "$SYSTEMD_MODE" = none ] && { say "systemd none: no units written"; return; }
  run mkdir -p "$(unit_dir)"
  local svc after wants
  for svc in "${SERVICES[@]}"; do
    case "$svc" in
      model-manager|tools) after="network.target"; wants="" ;;
      agents) after="network.target private-ai-model-manager.service private-ai-tools.service"
              wants="private-ai-model-manager.service private-ai-tools.service" ;;
      tailnet) after="network.target private-ai-web.service"; wants="private-ai-web.service" ;;
      web) after="network.target private-ai-agents.service private-ai-model-manager.service"
           wants="private-ai-agents.service private-ai-model-manager.service" ;;
    esac
    say "writing $(unit_dir)/$(unit_name "$svc")"
    if [ "$DRY_RUN" -eq 0 ]; then
      {
        echo "[Unit]"
        echo "Description=Private AI $svc"
        echo "After=$after"
        [ -n "$wants" ] && echo "Wants=$wants"
        echo
        echo "[Service]"
        echo "Type=simple"
        [ "$SYSTEMD_MODE" = system ] && echo "User=$RUN_USER"
        echo "WorkingDirectory=$PREFIX/services/$svc"
        if [ "$svc" = tailnet ] || [ "$svc" = agents ]; then
          # agents runs from the venv too: fastembed lives there.
          echo "ExecStart=$PREFIX/venv/bin/python $PREFIX/services/$svc/manager.py $PREFIX/config"
          echo "RestartPreventExitStatus=78"
        else
          echo "ExecStart=/usr/bin/env python3 $PREFIX/services/$svc/manager.py $PREFIX/config"
        fi
        echo "Environment=PYTHONUNBUFFERED=1"
        echo "Environment=AI_SYSTEM_CONFIG_DIR=$PREFIX/config"
        echo "StandardOutput=append:$PREFIX/logs/$svc/service.log"
        echo "StandardError=append:$PREFIX/logs/$svc/service.log"
        echo "Restart=on-failure"
        echo "RestartSec=3"
        echo
        echo "[Install]"
        if [ "$SYSTEMD_MODE" = system ]; then
          echo "WantedBy=multi-user.target"
        else
          echo "WantedBy=default.target"
        fi
      } > "$(unit_dir)/$(unit_name "$svc")"
    fi
  done
  run systemctl_cmd daemon-reload
  for svc in "${SERVICES[@]}"; do
    run systemctl_cmd enable "$(unit_name "$svc")"
  done
  if [ "$NO_START" -eq 0 ]; then
    for svc in model-manager tools agents web tailnet; do
      say "starting $(unit_name "$svc")"
      run systemctl_cmd restart "$(unit_name "$svc")"
    done
  fi
}

start_background() {
  # Test mode without systemd: same services, pid files in logs/.
  # A re-run restarts them (like systemctl restart above) so new
  # code and an explicitly changed --port-base actually take
  # effect instead of the old processes keeping the old ports.
  local svc pidfile pid cmdline cwd i
  for svc in model-manager tools agents web; do
    pidfile="$PREFIX/logs/$svc/service.pid"
    if [ -f "$pidfile" ]; then
      pid="$(cat "$pidfile" 2>/dev/null || true)"
      cmdline=""
      [ -n "$pid" ] && [ -r "/proc/$pid/cmdline" ] && \
        cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline")"
      # Background services run as "python3 manager.py <config>"
      # from their service dir, so identity is cwd + config path,
      # not a full manager.py path in argv.
      cwd=""
      [ -n "$pid" ] && cwd="$(readlink "/proc/$pid/cwd" 2>/dev/null || true)"
      if [ "$cwd" = "$PREFIX/services/$svc" ]; then
        case "$cmdline" in
          *"$PREFIX/config"*)
          say "stopping $svc pid $pid for restart"
          if [ "$DRY_RUN" -eq 0 ]; then
            kill "$pid" 2>/dev/null || true
            for i in 1 2 3 4 5 6 7 8 9 10; do
              kill -0 "$pid" 2>/dev/null || break
              sleep 0.5
            done
            kill -9 "$pid" 2>/dev/null || true
          fi
          ;;
        esac
      fi
      run rm -f "$pidfile"
    fi
    say "starting $svc in background"
    if [ "$DRY_RUN" -eq 0 ]; then
      mkdir -p "$PREFIX/logs/$svc"
      (cd "$PREFIX/services/$svc" && AI_SYSTEM_CONFIG_DIR="$PREFIX/config" \
        exec nohup python3 manager.py "$PREFIX/config" \
        >> "$PREFIX/logs/$svc/service.log" 2>&1 < /dev/null) &
      echo $! > "$pidfile"
    fi
  done
}

fix_ownership() {
  if [ "$(id -u)" -eq 0 ]; then
    run chown -R "$RUN_USER:$RUN_USER" "$PREFIX"
    # Secrets stay 600 even after the recursive chown.
    run chmod 600 "$PREFIX/config/secrets.json"
  fi
}

print_next_steps() {
  cat <<EOF

Installed in $PREFIX
  model-manager  http://127.0.0.1:$PORT_BASE/status
  agents         http://127.0.0.1:$((PORT_BASE + 1))/status
  web            http://127.0.0.1:$((PORT_BASE + 2))/
  tools          http://127.0.0.1:$((PORT_BASE + 3))/status

Next steps on a new disk:
  1. Engines are in $PREFIX/engines/ (unless --no-engines).
     Brains/models are manual, put weights in:
       $BASALT_DIR
       $OLLAMA_DIR
  2. Check start_cmd/stop_cmd in $PREFIX/config/engines.json;
     Basalt expects $BASALT_DIR/model.basalt (rename/symlink yours).
  3. Tailnet is a local tsnet process (RoleForge), no system
     Tailscale. Auth key state: $TAILSCALE_KEY_STATE.
     If skipped, re-run this script and paste the key at the
     prompt (or set TAILSCALE_AUTH_KEY), enable HTTPS certs in
     Tailscale admin, then: systemctl restart private-ai-tailnet
  4. Re-running this script is safe: config, tokens and data stay.
EOF
  cat <<LAYOUT

Layout:
  $PREFIX/services/   code
  $PREFIX/workspace/  agents/<id> personality, memory, conversations, workspace
  $PREFIX/data/       checkpoints
  $PREFIX/logs/       by owner: model-manager agents tools web engines
  $PREFIX/config/     system.json engines.json secrets.json (600)
  $PREFIX/engines/    Basalt/Ollama binaries
  $PREFIX/models/     model weights placeholder
LAYOUT
  if [ "$SYSTEMD_MODE" != none ]; then
    echo "Services are enabled in systemd and return after reboot."
  fi
}

main() {
  say "private AI install: prefix=$PREFIX user=$RUN_USER ports=$PORT_BASE-$((PORT_BASE + 3)) systemd=$SYSTEMD_MODE dry-run=$DRY_RUN"
  check_python
  if [ "$UNINSTALL" -eq 1 ]; then uninstall; exit 0; fi
  check_ports
  install_rust
  create_user
  run mkdir -p "$PREFIX"
  copy_services
  create_directories
  create_secrets
  prompt_tailscale_auth_key
  download_engines
  write_configs
  install_venv
  install_qdrant
  fix_ownership
  write_units
  if [ "$SYSTEMD_MODE" = none ] && [ "$START_NOW" -eq 1 ] && [ "$NO_START" -eq 0 ]; then
    start_background
  fi
  print_next_steps
}

main
