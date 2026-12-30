"""Private error logging for the model manager.

One format everywhere: clients get generic errors, details (URLs,
paths, raw exceptions) go to the private server log through here.
"""
import sys


def log_private(context, error):
    print(f"model-manager: {context}: {error!r}",
          file=sys.stderr, flush=True)
