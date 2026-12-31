"""Exec tool: run a shell command with a timeout and an output cap.

Without root the command runs in a bubblewrap sandbox: only the
allowed dirs are bound writable, system dirs read-only, no /etc,
no home, and no direct network. The one network door is the
allowlist proxy (netproxy.py): https_proxy inside points at a
forwarder to a Unix socket bound in from outside, and only
Package-registry hosts (GitHub, PyPI, crates.io, Maven
Central, Google Maven, Gradle, JetBrains) on port 443 pass (exec_network_allowlist in config;
empty list = no network at all). A working-dir check alone is
not a boundary, because `cat /etc/hostname` ignores the working
dir. With root the command runs directly, anywhere. Every call
is logged by the server.

exec_sandbox=false does not quietly drop that boundary: non-root
exec is refused (fail closed) unless the config also sets
exec_unsandboxed_ack=true, an explicit acknowledgement that
non-root commands then run direct with only the working-dir
check. With the ack, every such call logs a loud warning to
stderr and its result header says UNSANDBOXED. The default
(exec_sandbox true, no ack) is unchanged.

Output is read as it comes, up to exec_output_limit_bytes total for
stdout+stderr. A command that floods (yes, cat of a huge tree) is
killed at the cap instead of filling RAM until the timeout; the
caller gets what fit plus a note. Timeout also kills the whole
process group and returns the partial output.
"""
import os
import selectors
import shutil
import signal
import subprocess
import sys
import time

from netproxy import DEFAULT_ALLOWLIST, AllowlistProxy
from permissions import Rejected, allowed_dirs, resolve_path

PROXY_PORT = 3128
PROXY_DIR_INSIDE = "/run/github-proxy"

# Starts the in-sandbox forwarder, waits for its ready file,
# then runs the user's command ($1) and exits with its code.
SANDBOX_WRAPPER = (
    "python3 {dir}/forwarder.py {dir}/proxy.sock {port} "
    "{dir}/ready & FPID=$!; "
    "i=0; while [ ! -e {dir}/ready ] && [ $i -lt 50 ]; do "
    "sleep 0.1; i=$((i+1)); done; "
    "sh -c \"$1\"; rc=$?; kill $FPID 2>/dev/null; exit $rc"
).format(dir=PROXY_DIR_INSIDE, port=PROXY_PORT)

DEFAULT_OUTPUT_LIMIT_BYTES = 262144

SANDBOX_NO_DIRS = (
    "exec sandbox has no allowed directories configured; "
    "set allowed_dirs in the tools config or use root")

SANDBOX_OFF_NO_ACK = (
    "exec without root is refused: exec_sandbox is false but "
    "exec_unsandboxed_ack is not true, so there is no sandbox "
    "boundary; set exec_sandbox true, or set "
    "exec_unsandboxed_ack true to explicitly accept direct "
    "unsandboxed exec, or use root")


def sandbox_argv(config, cwd, command, dirs=None, proxy=None):
    if dirs is None:
        dirs = allowed_dirs(config)
    if not dirs:
        # With nothing bound, the sandbox working dir would not
        # exist inside and bwrap would fail with a confusing
        # message. Say what is actually wrong instead.
        raise Rejected(SANDBOX_NO_DIRS)
    argv = [shutil.which("bwrap"),
            "--ro-bind", "/usr", "/usr",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
            "--symlink", "usr/bin", "/bin",
            "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--unshare-all", "--die-with-parent",
            # No home inside; git still wants one for config.
            "--setenv", "HOME", "/tmp",
            "--setenv", "GIT_TERMINAL_PROMPT", "0"]
    if os.path.isdir("/etc/ssl"):
        # CA certificates only, so git/curl can verify TLS to
        # the allowlisted hosts. Rest of /etc stays hidden.
        argv += ["--ro-bind", "/etc/ssl", "/etc/ssl"]
    for allowed in dirs:
        argv += ["--bind", allowed, allowed]
    if proxy is not None:
        # The proxy temp dir (socket + forwarder) is the only
        # network door; https_proxy sends git/curl through it,
        # and the outside proxy enforces the GitHub allowlist.
        # Unsetting the env vars gains nothing: the namespace
        # itself has no route out and no DNS.
        proxy_url = f"http://127.0.0.1:{PROXY_PORT}"
        argv += ["--tmpfs", "/run",
                 "--bind", proxy.dir, PROXY_DIR_INSIDE,
                 "--setenv", "https_proxy", proxy_url,
                 "--setenv", "http_proxy", proxy_url,
                 "--setenv", "HTTPS_PROXY", proxy_url,
                 "--setenv", "HTTP_PROXY", proxy_url,
                 "--setenv", "no_proxy", "",
                 "--setenv", "NO_PROXY", ""]
        argv += ["--chdir", cwd, "sh", "-c", SANDBOX_WRAPPER,
                 "sh", command]
    else:
        argv += ["--chdir", cwd, "sh", "-c", command]
    return argv


def _kill_group(proc):
    """Kill the process group, escalating to SIGKILL. Reaps proc."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def _run_capped(argv_or_command, shell, cwd, timeout, output_limit):
    """Run, streaming output with a hard byte cap.

    Returns (returncode, stdout_bytes, stderr_bytes, note) where
    note is "", "output_limit" or "timeout". Memory stays bounded
    by output_limit no matter what the command prints.
    """
    proc = subprocess.Popen(
        argv_or_command, shell=shell, cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True)
    chunks = {proc.stdout: [], proc.stderr: []}
    total = 0
    note = ""
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    for stream in chunks:
        os.set_blocking(stream.fileno(), False)
        selector.register(stream, selectors.EVENT_READ)
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                note = "timeout"
                _kill_group(proc)
                break
            events = selector.select(timeout=min(remaining, 0.5))
            if not events and proc.poll() is not None:
                # Process ended; one last non-blocking drain below.
                events = [(key, None) for key in
                          list(selector.get_map().values())]
                drained = [_drain(key.fileobj, chunks, output_limit)
                           for key, _ in events]
                if not any(drained):
                    break
                continue
            for key, _ in events:
                stream = key.fileobj
                try:
                    data = os.read(stream.fileno(), 65536)
                except BlockingIOError:
                    continue
                if not data:
                    selector.unregister(stream)
                    continue
                total += len(data)
                if total > output_limit:
                    keep = len(data) - (total - output_limit)
                    if keep > 0:
                        chunks[stream].append(data[:keep])
                    note = "output_limit"
                    _kill_group(proc)  # reaps proc, sets returncode
                    selector.close()
                    return (proc.wait(),
                            b"".join(chunks[proc.stdout]),
                            b"".join(chunks[proc.stderr]), note)
                chunks[stream].append(data)
    finally:
        selector.close()
    returncode = proc.wait()
    return (returncode, b"".join(chunks[proc.stdout]),
            b"".join(chunks[proc.stderr]), note)


def _drain(stream, chunks, output_limit):
    """Best-effort final read; True if anything was read."""
    try:
        data = os.read(stream.fileno(), 65536)
    except (BlockingIOError, OSError):
        return False
    if not data:
        return False
    used = sum(len(c) for parts in chunks.values() for c in parts)
    if used < output_limit:
        chunks[stream].append(data[:output_limit - used])
    return True


def exec_command(config, root, command, working_dir=None, timeout=None):
    dirs = allowed_dirs(config)
    if working_dir:
        cwd = resolve_path(config, working_dir, root)
    elif dirs:
        cwd = dirs[0]
    else:
        cwd = os.getcwd()
    if not os.path.isdir(cwd):
        raise Rejected("working directory is not a directory")
    limit = int(timeout or config.get("exec_timeout_seconds", 60))
    limit = min(limit, int(config.get("exec_timeout_max_seconds", 300)))
    limit = max(limit, 1)
    output_limit = int(config.get(
        "exec_output_limit_bytes", DEFAULT_OUTPUT_LIMIT_BYTES))
    output_limit = max(output_limit, 1024)
    sandboxed = not root and config.get("exec_sandbox", True)
    # Exactly true, not merely truthy: config.py validates the
    # type at load, and this keeps a stray value fail-closed.
    unsandboxed_ack = config.get("exec_unsandboxed_ack", False) is True
    if not root and not sandboxed:
        # Sandbox switched off in config. Fail closed unless the
        # operator explicitly acknowledged direct exec; with the
        # ack, say so loudly on every call, never silently.
        if not unsandboxed_ack:
            raise Rejected(SANDBOX_OFF_NO_ACK)
        print("WARNING: non-root exec running UNSANDBOXED "
              "(exec_sandbox=false, exec_unsandboxed_ack=true); "
              "only the working-dir check applies",
              file=sys.stderr, flush=True)
    if sandboxed and not dirs:
        raise Rejected(SANDBOX_NO_DIRS)
    if sandboxed and not shutil.which("bwrap"):
        raise Rejected("exec without root needs bubblewrap (bwrap), not found")
    if sandboxed:
        allowlist = config.get("exec_network_allowlist",
                               list(DEFAULT_ALLOWLIST))
        proxy = AllowlistProxy(allowlist).start() if allowlist else None
        try:
            returncode, out_b, err_b, note = _run_capped(
                sandbox_argv(config, cwd, command, dirs, proxy),
                False, cwd, limit, output_limit)
        finally:
            if proxy is not None:
                proxy.stop()
    else:
        returncode, out_b, err_b, note = _run_capped(
            command, True, cwd, limit, output_limit)
    out = out_b.decode("utf-8", "replace")
    err = err_b.decode("utf-8", "replace")
    if err:
        out += ("\n[stderr]\n" + err) if out else err
    where = ("sandbox" if sandboxed else "root" if root
             else "direct UNSANDBOXED (exec_unsandboxed_ack)")
    if note == "timeout":
        head = f"timeout after {limit}s ({where}): {command}"
        return (head + ("\n" + out if out else "")).rstrip()
    if note == "output_limit":
        out += (f"\n... (output limit {output_limit} bytes reached, "
                "process killed)")
    return f"[exit {returncode}] cwd={cwd} ({where})\n{out}".rstrip()
