"""Load config.json that sits next to the service.

All paths and ports come from there. No hard-coded paths in code,
so the same project runs on the current server and later on the
new NVMe by changing config only.
"""
import json
import os

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(path=None):
    if path is None:
        path = os.path.join(SERVICE_DIR, "config.json")
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    static_dir = config.get("static_dir", ".")
    if not os.path.isabs(static_dir):
        static_dir = os.path.join(SERVICE_DIR, static_dir)
    config["static_dir"] = os.path.normpath(static_dir)
    return config
