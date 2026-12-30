#!/usr/bin/env python3
"""Model manager entry point.

Code lives in src/, one topic per file:
  src/config.py         names the service for the central config
  src/central_config.py shim to shared/central_config.py (one copy)
  src/engines.py        engine state, refresh/status, operation lock
  src/probes.py         is-up / resident-model / loopback probes
  src/start_engine.py   starting an engine (validation, guard, load)
  src/stop_engine.py    stopping engines, emergency unload
  src/brain.py          chat through whichever engine is loaded
  src/cancellation.py   shim to shared/cancellation.py (stop generation)
  src/guards.py         protection mechanisms
  src/memory.py         memory scan tool
  src/errors.py         private error logging, one format
  src/tokens.py         internal/root token files, fail closed
  src/server.py         HTTP interface
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from config import load_config
from server import serve

if __name__ == "__main__":
    serve(load_config(sys.argv[1] if len(sys.argv) > 1 else None))
