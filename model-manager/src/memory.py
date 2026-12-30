"""Memory scan tool: what is in memory right now, plus CPU load."""
import glob
import os
import subprocess
import threading
import time

from errors import log_private


# nvidia-smi can hang for a long time while a model is loading or
# the driver is busy. The hardware monitor polls every 2 seconds,
# so a probe must fail fast and report "unavailable" for the GPU
# part only, never stall the whole /memory answer (RAM and CPU are
# cheap local reads and must still come back).
_NVIDIA_TIMEOUT = 3


def _run(command, timeout=_NVIDIA_TIMEOUT):
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(
            f"{command[0]} exited {result.returncode}: "
            f"{result.stderr.strip()[:200]}")
    return result.stdout.strip()


# --- CPU load from /proc/stat -------------------------------------------
# Percent is a delta between two samples, never a since-boot average.
# A recent cached sample is reused; otherwise we take two samples a
# short interval apart so a single /memory call still answers with a
# current value instead of an average over however long the settings
# screen was closed.
_CPU_SAMPLE_INTERVAL = 0.2   # seconds between the two fresh samples
_CPU_CACHE_MAX_AGE = 2.0     # reuse the previous sample up to this age
_cpu_lock = threading.Lock()
_cpu_previous = None         # (monotonic_time, {name: (idle, total)})


def _read_proc_stat():
    """{cpu name: (idle_all, total)} for "cpu" and each "cpuN"."""
    samples = {}
    with open("/proc/stat", encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if not parts or not parts[0].startswith("cpu"):
                continue
            name = parts[0]
            if name != "cpu" and not name[3:].isdigit():
                continue
            values = [int(v) for v in parts[1:9]]
            # user nice system idle iowait irq softirq steal
            # (guest/guest_nice are already counted inside user/nice)
            idle_all = values[3] + values[4]
            total = sum(values)
            samples[name] = (idle_all, total)
    return samples


def _percent(previous, current):
    idle_delta = current[0] - previous[0]
    total_delta = current[1] - previous[1]
    if total_delta <= 0:
        return 0.0
    busy = 100.0 * (1.0 - idle_delta / total_delta)
    return round(max(0.0, min(100.0, busy)), 1)


def _cpu_temperature():
    """CPU package temperature in Celsius, or None if not exposed.

    AMD exposes k10temp (Tctl), Intel coretemp (Package id 0); some
    boards expose cpu_thermal. Prefer the package/Tctl sensor over a
    single CCD/core sensor.
    """
    preferred_labels = ("tctl", "package", "cpu")
    fallback = None
    for hwmon in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            with open(os.path.join(hwmon, "name"), encoding="utf-8") as f:
                sensor = f.read().strip()
        except OSError:
            continue
        if sensor not in ("k10temp", "coretemp", "cpu_thermal", "zenpower"):
            continue
        for input_path in sorted(glob.glob(os.path.join(hwmon, "temp*_input"))):
            try:
                with open(input_path, encoding="utf-8") as f:
                    milli = int(f.read().strip())
            except (OSError, ValueError):
                continue
            if not 0 < milli < 150000:
                continue
            label_path = input_path.replace("_input", "_label")
            try:
                with open(label_path, encoding="utf-8") as f:
                    label = f.read().strip()
            except OSError:
                label = ""
            if any(word in label.lower() for word in preferred_labels):
                return round(milli / 1000.0, 1)
            if fallback is None:
                fallback = round(milli / 1000.0, 1)
    return fallback


def scan_cpu():
    """Total CPU %, per-core %, core count, and temperature if any."""
    global _cpu_previous
    now = time.monotonic()
    current = _read_proc_stat()
    with _cpu_lock:
        previous = _cpu_previous
    age = now - previous[0] if previous else None
    if age is None or age < 0.15 or age > _CPU_CACHE_MAX_AGE:
        # Fresh pair of samples. The sleep is outside the lock:
        # parallel /memory calls sample in parallel instead of
        # queueing behind each other's interval.
        previous = (now, current)
        time.sleep(_CPU_SAMPLE_INTERVAL)
        now = time.monotonic()
        current = _read_proc_stat()
    with _cpu_lock:
        if _cpu_previous is None or _cpu_previous[0] <= now:
            _cpu_previous = (now, current)

    before = previous[1]
    cores = []
    index = 0
    while f"cpu{index}" in current:
        name = f"cpu{index}"
        if name in before:
            cores.append(_percent(before[name], current[name]))
        index += 1
    report = {
        "percent": _percent(before["cpu"], current["cpu"])
        if "cpu" in before and "cpu" in current else None,
        "cores": cores,
        "core_count": len(cores),
        "temp_c": _cpu_temperature(),
    }
    return report


def _gpu_probe():
    """(used_mib, total_mib, util_percent) from one nvidia-smi call.

    One call for VRAM and GPU load together: two sequential calls
    doubled the stall when nvidia-smi hangs during a model load.
    """
    line = _run([
        "nvidia-smi",
        "--query-gpu=memory.used,memory.total,utilization.gpu",
        "--format=csv,noheader,nounits",
    ]).splitlines()[0]
    used, total, util = [int(part.strip())
                          for part in line.split(",")[:3]]
    return used, total, util


def _gpu_memory_mib():
    used, total, _util = _gpu_probe()
    return used, total


def _meminfo():
    """Raw /proc/meminfo as {key: "value kB"} strings."""
    info = {}
    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            if ":" in line:
                key, value = line.split(":", 1)
                info[key.strip()] = value.strip()
    return info


def memory_snapshot():
    """Numeric VRAM/RAM snapshot for before/after comparisons.

    Values are None when a probe fails; callers must not invent
    freed amounts from missing data. This is the one place that
    runs the GPU-total query and parses meminfo; scan_memory
    formats its report from a snapshot instead of repeating both.
    """
    snapshot = {
        "vram_used_mib": None,
        "vram_total_mib": None,
        "gpu_util_percent": None,
        "ram_total_kb": None,
        "ram_available_kb": None,
        "ram_used_kb": None,
    }
    try:
        used, total, util = _gpu_probe()
        snapshot["vram_used_mib"] = used
        snapshot["vram_total_mib"] = total
        snapshot["gpu_util_percent"] = util
    except Exception as error:
        log_private("vram snapshot failed", error)
    try:
        info = _meminfo()
        total = int(info["MemTotal"].split()[0])
        available = int(info["MemAvailable"].split()[0])
        snapshot["ram_total_kb"] = total
        snapshot["ram_available_kb"] = available
        snapshot["ram_used_kb"] = total - available
    except Exception as error:
        log_private("ram snapshot failed", error)
    return snapshot


def _compute_apps():
    lines = _run([
        "nvidia-smi",
        "--query-compute-apps=pid,process_name,used_memory",
        "--format=csv,noheader",
    ])
    return [line.strip() for line in lines.splitlines() if line.strip()]


def scan_memory(engines_state):
    """VRAM per process, total VRAM, free system RAM, and CPU load.

    The two nvidia-smi probes run in parallel with a short timeout:
    worst case the GPU part reports unavailable after ~3 seconds
    while RAM and CPU still answer, instead of the whole endpoint
    stalling ~28 seconds and the monitor showing nothing at all.
    """
    report = {"vram": None, "ram": None, "cpu": None}

    results = {}

    def probe(name, fn):
        try:
            results[name] = fn()
        except Exception as error:
            log_private(f"{name} scan failed", error)
            results[name] = None

    threads = [
        threading.Thread(target=probe, args=("vram", _compute_apps)),
        threading.Thread(
            target=probe, args=("snapshot", memory_snapshot)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=_NVIDIA_TIMEOUT + 2)

    if results.get("vram") is not None:
        report["vram"] = results["vram"]
    else:
        report["vram_error"] = "unavailable"

    snapshot = results.get("snapshot") or {}
    if snapshot.get("vram_used_mib") is not None:
        report["vram_total"] = (
            f"{snapshot['vram_used_mib']} MiB, "
            f"{snapshot['vram_total_mib']} MiB")
        report["gpu_util_percent"] = snapshot.get("gpu_util_percent")
    elif "vram_error" not in report:
        report["vram_error"] = "unavailable"
    if snapshot["ram_total_kb"] is not None:
        report["ram"] = {
            "MemTotal": f"{snapshot['ram_total_kb']} kB",
            "MemAvailable": f"{snapshot['ram_available_kb']} kB",
        }
    else:
        report["ram_error"] = "unavailable"

    try:
        report["cpu"] = scan_cpu()
    except Exception as error:
        log_private("cpu scan failed", error)
        report["cpu_error"] = "unavailable"

    report["engines"] = engines_state
    return report
