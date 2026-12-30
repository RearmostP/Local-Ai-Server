"""Config for the model-manager service: central three files.

See central_config.py: config/system.json, config/engines.json,
config/secrets.json. This file only names the service.
"""
import os

from central_config import load_central

SERVICE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(path=None):
    return load_central("model-manager", SERVICE_DIR, path)
