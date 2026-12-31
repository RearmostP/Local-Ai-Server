"""Shim: the real cancellation code lives once in shared/.

Repo layout: <root>/shared/cancellation.py next to the service
dirs. Install layout: <prefix>/services/shared/ next to
services/<name>/. Live layout: <root>/shared/ next to the service
dirs. Search upward from this file for shared/cancellation.py
and load it; no copy of the logic lives here.
"""
import importlib.util
import os


def _load_shared():
    here = os.path.dirname(os.path.abspath(__file__))
    for up in ("..", "../..", "../../.."):
        candidate = os.path.normpath(
            os.path.join(here, up, "shared", "cancellation.py"))
        if os.path.isfile(candidate):
            spec = importlib.util.spec_from_file_location(
                "shared_cancellation", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError(
        "shared/cancellation.py not found above " + here)


_shared = _load_shared()
CancelledError = _shared.CancelledError
CancellationRegistry = _shared.CancellationRegistry
cancellable_json_request = _shared.cancellable_json_request
cancellable_stream_request = _shared.cancellable_stream_request
valid_request_id = _shared.valid_request_id
