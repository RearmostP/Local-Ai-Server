#!/usr/bin/env python3
"""Local tsnet process via RoleForge (pip: roleforge-core).

No system Tailscale install: RoleForge's embedded tsnet helper joins
the tailnet as its own node and proxies HTTPS (MagicDNS cert) to the
local web service. Auth key is manual, in config/secrets.json
(tailscale_auth_key). State lives in data/tailnet/.
"""
import json, os, signal, sys, time
from pathlib import Path

def main():
    config_dir = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("AI_SYSTEM_CONFIG_DIR", "config"))
    root = config_dir.resolve().parent
    system = json.loads((config_dir / "system.json").read_text())
    secrets = json.loads((config_dir / "secrets.json").read_text())
    cfg = system.get("tailnet", {})
    if not cfg.get("enabled", True):
        print("tailnet disabled in config/system.json"); return 0
    hostname = cfg.get("hostname", "private-ai")
    listen_port = int(cfg.get("listen_port", 443))
    web_port = int(system["ports"]["web"])
    state_dir = root / "data" / "tailnet"
    state_dir.mkdir(parents=True, exist_ok=True)
    auth_key = (secrets.get("tailscale_auth_key") or "").strip()
    has_state = any(state_dir.rglob("*.state")) or any(state_dir.iterdir())
    if not auth_key and not has_state:
        print("tailnet: no auth key. Create one in Tailscale admin "
              "(Settings > Keys, reusable+ephemeral recommended), put it in "
              "config/secrets.json as tailscale_auth_key, enable HTTPS "
              "certificates for the tailnet, then restart private-ai-tailnet.")
        return 78  # EX_CONFIG, systemd will not restart-loop
    # .rfg references an env file (600) so the key is not in the role file.
    env_path = state_dir / "tailnet.env"
    env_path.write_text(
        f"TAILSCALE_HOSTNAME={hostname}\n"
        f"TAILSCALE_AUTH_KEY={auth_key}\n"
        f"TAILSCALE_STATE_DIR={state_dir}\n"
        f"TAILSCALE_PROXY_TARGET=http://127.0.0.1:{web_port}\n"
        f"TAILSCALE_PROXY_LISTEN_PORT={listen_port}\n"
        f"TAILSCALE_PROXY_HTTPS=true\n")
    env_path.chmod(0o600)
    rfg_path = state_dir / "tailnet.rfg"
    rfg_path.write_text(
        '@role Tailscale\n'
        f'env_file = "{env_path}"\n'
        'connect.settings {\n  hostname = ""\n  auth_key = ""\n  state_dir = "."\n}\n'
        'proxy.settings {\n  https = true\n  target = "http://127.0.0.1:18112"\n  listen_port = 443\n}\n')
    import roleforge
    project = roleforge.load(str(rfg_path))
    project.tailscale.connect()
    project.tailscale.proxy.start()
    print("tailnet up:", json.dumps(project.tailscale.status()), flush=True)
    stop = False
    def _stop(*_):
        nonlocal stop; stop = True
    signal.signal(signal.SIGTERM, _stop); signal.signal(signal.SIGINT, _stop)
    while not stop:
        time.sleep(5)
    project.tailscale.disconnect()
    return 0

if __name__ == "__main__":
    sys.exit(main())
