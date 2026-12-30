# tailnet

Local tsnet process, no system Tailscale install. Uses David's
RoleForge library (`pip install roleforge-core`, import `roleforge`):
embedded `tsnet.Server`, `ListenTLS` MagicDNS HTTPS, auth key only.

- Config: `config/system.json` -> `tailnet` (hostname, listen_port)
- Secret: `config/secrets.json` -> `tailscale_auth_key`
  (install.sh prompts for it, hidden input; Enter or
  `--skip-tailscale-key` skips, `TAILSCALE_AUTH_KEY` env var
  is the non-interactive option; file mode 600)
- State: `data/tailnet/` (node identity, survives restarts)
- Proxies tailnet HTTPS 443 -> local web service port.
- No auth key and no state: exits 78 with instructions, no loop.
- Manual once: create auth key in Tailscale admin, enable HTTPS
  certificates for the tailnet.
