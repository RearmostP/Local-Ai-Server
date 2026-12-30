#!/usr/bin/env python3
"""Web service entry point.

Code lives in src/, one topic per file:
  src/config.py          web config wrapper; CSRF token re-read
                         from config/secrets.json per request
  src/central_config.py  shim loading shared/central_config.py
                         (the one central config implementation)
  src/proxy.py           API calls to agents and model manager
  src/server.py          HTTP interface: pages plus same-origin API

Browser code lives in js/, one topic per file: state, api, util,
markdown, toast, sidebar, chat, settings (hardware/agents),
engines (engine/model actions), main (startup).

The browser talks only to this service. Chat goes to an agent,
never directly to the brain.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from config import load_config
from server import serve

if __name__ == "__main__":
    serve(load_config(sys.argv[1] if len(sys.argv) > 1 else None))
