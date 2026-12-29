#!/usr/bin/env python3
"""Agents service entry point.

Code lives in src/, one topic per file:
  src/config.py      load config.json
  src/registry.py    agent definitions: personality, tools, memory
  src/checkpoint.py  save agent memory before an aggressive unload
  src/server.py      HTTP interface

Nobody talks to a language model directly. They talk to an agent.
The agent is the personality, its tools are defined on the agent,
and the model behind it is only the brain, reached through the
model manager.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from config import load_config
from server import serve

if __name__ == "__main__":
    # Optional config path, for trying the service with a test config.
    serve(load_config(sys.argv[1] if len(sys.argv) > 1 else None))
