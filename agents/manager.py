#!/usr/bin/env python3
"""Agents service entry point.

Code lives in src/, one topic per file:
  src/central_config.py shim to shared/central_config.py (one copy)
  src/config.py      names this service, loads the central config
  src/registry.py    agent definitions: personality, tools, memory
  src/checkpoint.py  snapshot agent memory before an aggressive unload
  src/errors.py      generic client errors, detail to private log
  src/tokens.py      shared-secret token contract, fail closed
  src/chat.py        chat through an agent, tool loop, session lock
  src/prompt.py      prompt hierarchy with a character budget
  src/workspace.py   agent workspace, session files, safe session ids
  src/sessions.py    list / search / rename / read / delete sessions
  src/attachments.py attachment save, limits, cleanup
  src/tools_client.py talk to the tools service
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
