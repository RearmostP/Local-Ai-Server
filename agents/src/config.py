"""Load config.json that sits next to the service.

All paths, ports and agent definitions come from there. No
hard-coded paths in code, so the same project runs on the current
server and later on the new NVMe by changing config only.
"""
import json
import os

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(path=None):
    if path is None:
        path = os.path.join(SERVICE_DIR, "config.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)
