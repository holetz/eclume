"""The one reader of the machine: may heavy work start now?

`read` answers `ok`, `hold` or `unknown` from what the system gives with no privilege and no package;
`wait` answers the same after waiting for a `hold` to clear. It never stops, pauses or kills work.
On Linux a read opens files only: no process per value (`nvidia-smi` runs only with `gpu=True`).

A signal whose `limit` is `None` is shown and never holds: CPU and memory pressure have no default
limit until one is measured, and only the NVMe temperature has one. A reading that fails marks its own signal `unknown`, no other.
Limits come from `shared.machineGuard` in the user and local layers, never from the versioned file.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field

from quenching.common.checkouts import primary_twin
from quenching.common.config import _load_local_layer, _load_user_layer, find_repo_root

PROC = "/proc"
SYS = "/sys"
SHM = "/dev/shm"
PLATFORM = sys.platform

CLEAR_SECONDS = 20
POLL_SECONDS = 5
NVME_LIMIT_C = 74

# `None` is a limit derived from the machine (free memory, RAM disk) or no default limit at all
# (memory and CPU pressure, and the temperature of every sensor but the NVMe one).
DEFAULTS = {
    "enabled": True,
    "waitSeconds": 300,
    "ioPressurePercent": 25,
    "memoryPressurePercent": None,
    "cpuPressurePercent": None,
    "minMemoryMb": None,
    "minDiskMb": 2048,
    "minRamDiskMb": None,
    "maxTemperatureC": None,
    "maxGpuPercent": 90,
}


@dataclass(frozen=True)
class Reading:
    state: str
    reasons: tuple[str, ...] = ()
    signals: dict = field(default_factory=dict)
    free: tuple[str, ...] = ()      # what to free: the hold that waiting cannot cure


def settings(root: str | None = None) -> tuple[dict, list[str]]:
    """The effective `shared.machineGuard` and the warnings. Never reads the versioned file."""
    values, warnings = dict(DEFAULTS), []
    try:
        repo = find_repo_root(root or os.getcwd())
        layers = [_load_user_layer()]
        twin = primary_twin(repo)
        layers += [_load_local_layer(path) for path in (twin, repo) if path]
    except Exception as exc:  # a configuration that cannot be read never breaks the read
        return values, [f"shared.machineGuard cannot be read ({exc}); defaults apply"]
    for layer in layers:
        shared = layer["namespaces"].get("shared")
        block = shared.get("machineGuard") if isinstance(shared, dict) else None
        if block is None:
            continue
        if not isinstance(block, dict):
            warnings.append("shared.machineGuard is not an object; ignored")
            continue
        for key, value in block.items():
            if key not in DEFAULTS:
                warnings.append(f"shared.machineGuard.{key} is not a known key; ignored")
            elif (isinstance(value, bool) if key == "enabled" else
                  isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0):
                values[key] = value
            else:
                warnings.append(f"shared.machineGuard.{key} takes "
                                f"{'true or false' if key == 'enabled' else 'a number of 0 or more'}; "
                                f"{values[key]!r} applies")
    return values, warnings


def _text(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _linux() -> bool:
    return PLATFORM.startswith("linux")


def _wsl() -> bool:
    try:
        return _linux() and "microsoft" in _text(PROC, "sys/kernel/osrelease").lower()
    except OSError:
        return False


def _signal(value, limit, unit: str, over: bool = False) -> dict:
    return {"state": "hold" if over else "ok", "value": round(value, 1),
            "limit": None if limit is None else round(limit, 1), "unit": unit}


def _pressure(resource: str, limit) -> dict:
    first = _text(PROC, "pressure", resource).split("\n", 1)[0]
    value = float(dict(part.split("=") for part in first.split()[1:])["avg10"])
    return _signal(value, limit, "%", limit is not None and value > limit)


def _cpu(limit) -> dict:
    if PLATFORM == "darwin":
        value = os.getloadavg()[0] / os.cpu_count() * 100
        return _signal(value, limit, "% load", limit is not None and value > limit)
    return _pressure("cpu", limit)


def _memory_mb() -> tuple[float, float]:
    """`(available, total)` in MB."""
    if _linux():
        fields = dict(line.split(":", 1) for line in _text(PROC, "meminfo").splitlines() if ":" in line)
        return (int(fields["MemAvailable"].split()[0]) / 1024,
                int(fields["MemTotal"].split()[0]) / 1024)
    if PLATFORM == "darwin":
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, encoding="utf-8",
                             timeout=5, check=True).stdout
        head, *lines = out.splitlines()
        page = int(head.split("page size of")[1].split()[0])
        pages = dict(line.split(":", 1) for line in lines if ":" in line)
        idle = sum(int(pages[f"Pages {name}"].strip(" .")) for name in ("free", "inactive", "speculative"))
        return idle * page / 2**20, os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**20
    if PLATFORM == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        *((name, ctypes.c_ulonglong) for name in
                          ("total", "available", "totalPage", "availPage",
                           "totalVirtual", "availVirtual", "availExtended"))]

        status = Status(length=ctypes.sizeof(Status))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("GlobalMemoryStatusEx failed")
        return status.available / 2**20, status.total / 2**20
    raise OSError(f"free memory is not read on {PLATFORM}")


def _free_memory(configured) -> dict:
    available, total = _memory_mb()
    limit = configured if configured is not None else min(4096, total * 0.15)
    return _signal(available, limit, "MB", available < limit)


def _disk(path: str, limit) -> dict:
    free = shutil.disk_usage(path).free / 2**20
    return _signal(free, limit, "MB", free < limit)


def _ram_disk(configured) -> dict:
    if not _linux():
        raise OSError(f"the RAM disk is not read on {PLATFORM}")
    usage = shutil.disk_usage(SHM)
    limit = configured if configured is not None else min(1536, usage.total / 2**20 * 0.15)
    return _signal(usage.free / 2**20, limit, "MB", usage.free / 2**20 < limit)


def _temperature(configured) -> dict[str, dict]:
    """`temperature`, the sensor closest to its limit, and `otherTemperature`, the hottest of those
    with none. With no limited sensor, `temperature` shows the hottest. A failed sensor is left out."""
    if not _linux() or _wsl():
        raise OSError("temperature is not read on this platform")
    hwmon = os.path.join(SYS, "class/hwmon")
    worst = hottest = None
    for chip in os.listdir(hwmon):
        folder = os.path.join(hwmon, chip)
        try:
            name = _text(folder, "name").strip()
            inputs = [f for f in os.listdir(folder) if f.startswith("temp") and f.endswith("_input")]
        except OSError:
            continue
        if name == "nvme" and configured is None:      # the composite; each NVMe read costs ms
            inputs = [sensor for sensor in inputs if sensor == "temp1_input"]
        limit = NVME_LIMIT_C if configured is None and name == "nvme" else configured
        for sensor in inputs:
            try:
                value = int(_text(folder, sensor)) / 1000
            except (OSError, ValueError):
                continue
            if limit is None:
                hottest = value if hottest is None else max(hottest, value)
            elif worst is None or value - limit > worst[0] - worst[1]:
                worst = (value, limit)
    found = {}
    if worst is not None:
        found["temperature"] = _signal(*worst, "C", worst[0] >= worst[1])
    if hottest is not None:
        found["otherTemperature" if found else "temperature"] = _signal(hottest, None, "C")
    if not found:
        raise OSError("no temperature sensor can be read")
    return found


def _gpu_percents() -> list[float]:
    """Use and memory, in percent, of every GPU: from `/sys/class/drm`, else from `nvidia-smi`."""
    found: list[float] = []
    if _linux():
        drm = os.path.join(SYS, "class/drm")
        for card in os.listdir(drm) if os.path.isdir(drm) else []:
            device = os.path.join(drm, card, "device")
            try:
                found.append(float(_text(device, "gpu_busy_percent")))
                found.append(int(_text(device, "mem_info_vram_used")) * 100
                             / int(_text(device, "mem_info_vram_total")))
            except (OSError, ValueError, ZeroDivisionError):
                continue
    if found:
        return found
    if PLATFORM == "darwin":
        raise OSError("the GPU is not read on darwin")
    out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
                          "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, encoding="utf-8", timeout=5, check=True).stdout
    for line in out.strip().splitlines():
        use, used, total = (float(part) for part in line.split(","))
        found += [use, used * 100 / total]
    return found


def _gpu(limit) -> dict:
    value = max(_gpu_percents())
    return _signal(value, limit, "%", value >= limit)


_NAMES = {"ioPressure": "disk pressure", "memoryPressure": "memory pressure",
          "cpuPressure": "CPU pressure", "freeMemory": "free memory", "diskRoom": "disk room",
          "ramDiskRoom": "RAM disk room", "temperature": "temperature",
          "otherTemperature": "other temperature", "gpu": "GPU"}


def _reason(name: str, signal: dict) -> str:
    unit = signal["unit"]
    side = "under" if unit == "MB" else "at" if unit == "C" else "over"
    return f"{_NAMES[name]} {signal['value']:g} {unit} {side} {signal['limit']:g} {unit}"


def read(root: str | None = None, gpu: bool = False) -> Reading:
    """The state of the machine now. Never sleeps, and never raises on a missing source."""
    values, _ = settings(root)
    if not values["enabled"]:
        return Reading("unknown", ("guard off",))
    where = os.path.abspath(root) if root else "."
    probes = {
        "ioPressure": lambda: _pressure("io", values["ioPressurePercent"]),
        "memoryPressure": lambda: _pressure("memory", values["memoryPressurePercent"]),
        "cpuPressure": lambda: _cpu(values["cpuPressurePercent"]),
        "freeMemory": lambda: _free_memory(values["minMemoryMb"]),
        "diskRoom": lambda: _disk(where, values["minDiskMb"]),
        "ramDiskRoom": lambda: _ram_disk(values["minRamDiskMb"]),
        "temperature": lambda: _temperature(values["maxTemperatureC"]),
    }
    if gpu:
        probes["gpu"] = lambda: _gpu(values["maxGpuPercent"])
    signals = {}
    for name, probe in probes.items():
        try:
            found = probe()
            signals.update(found if name == "temperature" else {name: found})
        except Exception:  # this signal only; the others keep theirs and can still hold
            signals[name] = {"state": "unknown", "value": None, "limit": None, "unit": None}
    held = [name for name, signal in signals.items() if signal["state"] == "hold"]
    unread = [name for name, signal in signals.items() if signal["state"] == "unknown"]
    free = ()
    if "diskRoom" in held:
        disk = signals["diskRoom"]
        free = (f"{disk['limit'] - disk['value']:.0f} MB or more on the disk of "
                f"{os.path.abspath(where)}",)
    reasons = tuple(_reason(name, signals[name]) for name in held)
    reasons += tuple(f"{_NAMES[name]} cannot be read" for name in unread)
    return Reading("hold" if held else "unknown" if unread else "ok", reasons, signals, free)


def in_ci() -> bool:
    return bool(os.environ.get("CI"))


def wait(root: str | None = None, gpu: bool = False, timeout: float | None = None,
         stream=None) -> Reading:
    """The last reading once the machine is clear, the time ends, or waiting cannot cure the hold.

    Silent unless held. In CI it never holds: it returns the first reading."""
    reading = read(root, gpu)
    if reading.state != "hold" or in_ci():
        return reading
    stream = stream or sys.stderr
    if timeout is None:
        timeout = settings(root)[0]["waitSeconds"]

    def say(text: str) -> None:
        print(f"machine-hold: {text}", file=stream, flush=True)

    def stuck() -> None:
        say(f"waiting cannot cure it, free {'; '.join(reading.free)} ({'; '.join(reading.reasons)})")

    if reading.free:
        stuck()
        return reading
    say(f"waiting up to {timeout:g} s for: {'; '.join(reading.reasons)}")
    deadline = time.monotonic() + timeout
    clear_since = None
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(POLL_SECONDS, left))
        reading = read(root, gpu)
        if reading.free:
            stuck()
            return reading
        if reading.state == "hold":
            clear_since = None
            continue
        if clear_since is None:
            clear_since = time.monotonic()
        if time.monotonic() - clear_since >= CLEAR_SECONDS:
            return reading
    if reading.state == "hold":
        say(f"still held after {timeout:g} s: {'; '.join(reading.reasons)}")
    return reading
