"""Memory scan tool: what is in memory right now."""
import subprocess
import sys


def _run(command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    return result.stdout.strip()


def scan_memory(engines_state):
    """VRAM per process, total VRAM, and free system RAM."""
    report = {"vram": None, "ram": None}

    try:
        lines = _run([
            "nvidia-smi",
            "--query-compute-apps=pid,process_name,used_memory",
            "--format=csv,noheader",
        ])
        report["vram"] = [line.strip() for line in lines.splitlines() if line.strip()]
        report["vram_total"] = _run([
            "nvidia-smi",
            "--query-gpu=memory.used,memory.total",
            "--format=csv,noheader",
        ])
    except Exception as error:
        print(f"model-manager: vram scan failed: {error!r}",
              file=sys.stderr, flush=True)
        report["vram_error"] = "unavailable"

    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            info = {}
            for line in f:
                if ":" in line:
                    key, value = line.split(":", 1)
                    info[key.strip()] = value.strip()
        report["ram"] = {
            key: info[key]
            for key in ("MemTotal", "MemAvailable")
            if key in info
        }
    except Exception as error:
        print(f"model-manager: ram scan failed: {error!r}",
              file=sys.stderr, flush=True)
        report["ram_error"] = "unavailable"

    report["engines"] = engines_state
    return report
