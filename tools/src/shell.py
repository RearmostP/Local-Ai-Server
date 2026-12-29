"""Exec tool: run a shell command with a timeout.

Without root the command runs in a bubblewrap sandbox: only the
allowed dirs are bound writable, system dirs read-only, no /etc,
no home, no network. A working-dir check alone is not a boundary,
because `cat /etc/hostname` ignores the working dir. With root the
command runs directly, anywhere. Every call is logged by the server.
"""
import os
import shutil
import subprocess

from permissions import Rejected, allowed_dirs, resolve_path


def sandbox_argv(config, cwd, command):
    argv = [shutil.which("bwrap"),
            "--ro-bind", "/usr", "/usr",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
            "--symlink", "usr/bin", "/bin",
            "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--unshare-all", "--die-with-parent"]
    for allowed in allowed_dirs(config):
        argv += ["--bind", allowed, allowed]
    argv += ["--chdir", cwd, "sh", "-c", command]
    return argv


def exec_command(config, root, command, working_dir=None, timeout=None):
    if working_dir:
        cwd = resolve_path(config, working_dir, root)
    elif allowed_dirs(config):
        cwd = allowed_dirs(config)[0]
    else:
        cwd = os.getcwd()
    if not os.path.isdir(cwd):
        raise Rejected(f"working dir is not a directory: {cwd}")
    limit = int(timeout or config.get("exec_timeout_seconds", 60))
    limit = min(limit, int(config.get("exec_timeout_max_seconds", 300)))
    sandboxed = not root and config.get("exec_sandbox", True)
    if sandboxed and not shutil.which("bwrap"):
        raise Rejected("exec without root needs bubblewrap (bwrap), not found")
    try:
        if sandboxed:
            done = subprocess.run(
                sandbox_argv(config, cwd, command), timeout=limit,
                capture_output=True, text=True, errors="replace")
        else:
            done = subprocess.run(
                command, shell=True, cwd=cwd, timeout=limit,
                capture_output=True, text=True, errors="replace")
    except subprocess.TimeoutExpired:
        return f"timeout after {limit}s: {command}"
    out = done.stdout or ""
    if done.stderr:
        out += ("\n[stderr]\n" + done.stderr) if out else done.stderr
    where = "sandbox" if sandboxed else "root" if root else "direct"
    return f"[exit {done.returncode}] cwd={cwd} ({where})\n{out}".rstrip()
