#!/usr/bin/env python3
"""Model manager entry point.

Code lives in src/, one topic per file:
  src/config.py   load config.json
  src/engines.py  start, stop, status of Basalt / Ollama / ComfyUI
  src/guards.py   protection mechanisms
  src/memory.py   memory scan tool
  src/tokens.py   internal/root token files, fail closed
  src/server.py   HTTP interface
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from config import load_config
from server import serve

if __name__ == "__main__":
    serve(load_config())
