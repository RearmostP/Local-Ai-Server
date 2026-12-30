#!/usr/bin/env python3
"""Tools service entry point.

Code lives in src/, one topic per file:
  src/central_config.py  shim: loads shared/central_config.py
  src/config.py       config validation over the central config
  src/permissions.py  allowed dirs, root flag, tool levels
  src/registry.py     tool registry: name, description, schema, execute
  src/files.py        read / write / edit / list
  src/shell.py        exec with timeout and sandbox
  src/netproxy.py     GitHub-only allowlist proxy for the sandbox
  src/proxy_forwarder.py  in-sandbox TCP -> Unix socket forwarder
  src/web.py          web_search / web_fetch, no API keys
  src/tokens.py       internal/root token files, fail closed
  src/server.py       HTTP interface, call log

One service gives every tool, so every bug maps to one log in one
place. Permissions are enforced here, not in the agent: the agent
has no direct file access, it only asks this service.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from config import load_config
from server import serve

if __name__ == "__main__":
    serve(load_config(sys.argv[1] if len(sys.argv) > 1 else None))
