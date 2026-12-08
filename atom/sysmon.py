"""Resource usage of the Atom processes (CPU, memory, disk) for the Settings page. No extra dependencies: uses ps, vm_stat, launchctl, du."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

DISK_TTL = 300.0   # du over data/models (tens of GB) is slow: recompute at most every 5 minutes
_disk_cache: dict = {"at": 0.0, "value": None}
_disk_lock = asyncio.Lock()


def _run(*args: str, timeout: float = 5.0) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


def _processes() -> dict[int, dict]:
    out: dict[int, dict] = {}
    for line in _run("ps", "-axo", "pid=,ppid=,pcpu=,rss=,comm=").splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5:
            continue
        try:
            pid, ppid, cpu, rss = int(parts[0]), int(parts[1]), float(parts[2]), int(parts[3])
        except ValueError:
            continue
        out[pid] = {"pid": pid, "ppid": ppid, "cpu": cpu, "rss": rss * 1024, "comm": parts[4]}
    return out


def _launchd_pids(prefix: str) -> list[int]:
    pids = []
    for line in _run("launchctl", "list").splitlines():
        cols = line.split("\t")
        if len(cols) == 3 and cols[2].startswith(prefix) and cols[0].isdigit():
            pids.append(int(cols[0]))
    return pids


def _with_descendants(roots: list[int], procs: dict[int, dict]) -> set[int]:
    kids: dict[int, list[int]] = {}
    for p in procs.values():
        kids.setdefault(p["ppid"], []).append(p["pid"])
    seen: set[int] = set()
    stack = [r for r in roots if r in procs]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        stack.extend(kids.get(pid, []))
    return seen


def _sum(pids: set[int], procs: dict[int, dict]) -> dict:
    ps = [procs[p] for p in pids if p in procs]
    return {"processes": len(ps), "cpu_percent": round(sum(p["cpu"] for p in ps), 1), "rss_bytes": sum(p["rss"] for p in ps)}


def _memory() -> dict:
    total = int(_run("sysctl", "-n", "hw.memsize").strip() or 0)
    vm = _run("vm_stat")
    m = re.search(r"page size of (\d+) bytes", vm)
    page = int(m.group(1)) if m else 16384
    pages = {k: int(v) for k, v in re.findall(r"^(Pages [\w ]+?):\s+(\d+)\.", vm, re.M)}
    used = (pages.get("Pages active", 0) + pages.get("Pages wired down", 0) + pages.get("Pages occupied by compressor", 0)) * page
    return {"total_bytes": total, "used_bytes": used}


def _du(path: Path) -> int:
    if not path.exists():
        return 0
    out = _run("du", "-sk", str(path), timeout=120.0).split()
    return int(out[0]) * 1024 if out and out[0].isdigit() else 0


def _disk_sizes(data_dir: Path) -> dict:
    parts = {name: _du(data_dir / name) for name in ("models", "runs", "profiles", "images", "uploads")}
    rest = _du(data_dir) - sum(parts.values())
    parts["other"] = max(rest, 0)
    usage = shutil.disk_usage(data_dir if data_dir.exists() else Path("/"))
    return {"data_bytes": sum(parts.values()), "breakdown": parts, "volume_total_bytes": usage.total, "volume_free_bytes": usage.free}


async def _disk(data_dir: Path) -> dict | None:
    now = time.monotonic()
    if _disk_cache["value"] and now - _disk_cache["at"] < DISK_TTL:
        return _disk_cache["value"]
    async with _disk_lock:
        if _disk_cache["value"] and time.monotonic() - _disk_cache["at"] < DISK_TTL:
            return _disk_cache["value"]
        _disk_cache["value"] = await asyncio.to_thread(_disk_sizes, data_dir)
        _disk_cache["at"] = time.monotonic()
        return _disk_cache["value"]


def _snapshot_procs() -> dict:
    procs = _processes()
    own = _with_descendants([os.getpid()], procs)
    llm_roots = [p["pid"] for p in procs.values() if os.path.basename(p["comm"]) == "llama-server"]
    llm = _with_descendants(llm_roots, procs) - own
    img = _with_descendants(_launchd_pids("local.atom.image-"), procs) - own - llm
    groups = [
        {"key": "server", "label": "Atom server (incl. browsers, terminals)", **_sum(own, procs)},
        {"key": "llm", "label": "Language model server (llama.cpp)", **_sum(llm, procs)},
        {"key": "images", "label": "Image services", **_sum(img, procs)},
    ]
    return {
        "groups": groups,
        "total": _sum(own | llm | img, procs),
        "cpu_count": os.cpu_count() or 1,
        "load_avg": [round(x, 2) for x in os.getloadavg()],
        "memory": _memory(),
    }


async def snapshot(data_dir: Path) -> dict:
    snap, disk = await asyncio.gather(asyncio.to_thread(_snapshot_procs), _disk(data_dir))
    return {**snap, "disk": disk, "at": time.time()}


# ---------------------------------------------------------------- 24 h history
HISTORY_SECONDS = 24 * 3600
SAMPLE_EVERY = 60.0
_history: list[dict] = []


def _machine_cpu() -> float | None:
    """Machine-wide CPU busy % (user+sys) over ~1 s, from top's second sample."""
    lines = [l for l in _run("top", "-l", "2", "-s", "1", "-n", "0", timeout=15.0).splitlines() if l.startswith("CPU usage")]
    m = re.search(r"([\d.]+)% idle", lines[-1]) if lines else None
    return round(100 - float(m.group(1)), 1) if m else None


def _history_file(data_dir: Path) -> Path:
    return data_dir / "system_history.jsonl"


def _load_history(data_dir: Path) -> None:
    _history.clear()
    cutoff = time.time() - HISTORY_SECONDS
    try:
        for line in _history_file(data_dir).read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("t", 0) >= cutoff:
                _history.append(row)
    except OSError:
        pass


def _save_history(data_dir: Path) -> None:
    try:
        f = _history_file(data_dir)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text("\n".join(json.dumps(r) for r in _history) + "\n")
        tmp.replace(f)
    except OSError:
        pass


async def _sample(data_dir: Path) -> None:
    snap, cpu = await asyncio.gather(asyncio.to_thread(_snapshot_procs), asyncio.to_thread(_machine_cpu))
    disk = await _disk(data_dir)
    n = snap["cpu_count"]
    row = {
        "t": round(time.time()),
        "cpu": cpu if cpu is not None else round(min(100.0, snap["load_avg"][0] / n * 100), 1),
        "cpu_atom": round(min(100.0, snap["total"]["cpu_percent"] / n), 1),
        "mem": snap["memory"]["used_bytes"],
        "mem_atom": snap["total"]["rss_bytes"],
        "mem_total": snap["memory"]["total_bytes"],
    }
    if disk:
        row.update(disk_used=disk["volume_total_bytes"] - disk["volume_free_bytes"], disk_total=disk["volume_total_bytes"], disk_atom=disk["data_bytes"])
    _history.append(row)
    cutoff = time.time() - HISTORY_SECONDS
    while _history and _history[0]["t"] < cutoff:
        _history.pop(0)
    await asyncio.to_thread(_save_history, data_dir)


async def sampler(get_data_dir) -> None:
    """Background task: record a sample every minute (history survives restarts via data/system_history.jsonl)."""
    data_dir = get_data_dir()
    await asyncio.to_thread(_load_history, data_dir)
    while True:
        try:
            await _sample(get_data_dir())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(SAMPLE_EVERY)


def history() -> dict:
    return {"interval": SAMPLE_EVERY, "samples": list(_history)}
