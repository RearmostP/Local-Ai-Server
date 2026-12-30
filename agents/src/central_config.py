"""Shim: the real central config lives once in shared/.

Repo layout: <root>/shared/central_config.py next to the service
dirs. Install layout: <prefix>/services/shared/ next to
services/<name>/. Live layout: <root>/shared/ next to the service
dirs. Search upward from this file for shared/central_config.py
and load it; no copy of the logic lives here.
"""
import importlib.util
import os


def _load_shared():
    here = os.path.dirname(os.path.abspath(__file__))
    for up in ("..", "../..", "../../.."):
        candidate = os.path.normpath(
            os.path.join(here, up, "shared", "central_config.py"))
        if os.path.isfile(candidate):
            spec = importlib.util.spec_from_file_location(
                "shared_central_config", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError(
        "shared/central_config.py not found above " + here)


_shared = _load_shared()
DEFAULT_PORTS = _shared.DEFAULT_PORTS
find_config_dir = _shared.find_config_dir
load_central = _shared.load_central
