#!/usr/bin/env python3
"""Offline-development, one-shot READ-ONLY memory probe for issue #363.

No DB access, no journal cursor access, no exchange calls. Linux/systemd
cgroup v2 only for memory.events; absence is unknown, not zero.
"""
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

UNITS = (
    "trad-bot-scanner.service",
    "trad-bot-me-inverse-short-oos2-runtime.service",
    "trad-bot-me-inverse-short-oos2-v2-runtime.service",
    "trad-bot-me-inverse-short-v3-runtime.service",
    "trad-bot-me-entry-quality-prospective-oos.service",
    "trad-bot-monitor.service",
)
PROPS = ("ActiveState", "MainPID", "NRestarts",
         "ActiveEnterTimestampMonotonic", "ControlGroup", "MemoryCurrent",
         "MemoryMax", "EffectiveMemoryMax")


def number(value):
    """Parse nonnegative decimal integers only."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,20}", value):
        return None
    n = int(value)
    return n if n <= 2**63 - 1 else None


def limit(value):
    if value == "infinity" or value == "max":
        return {"kind": "unlimited", "bytes": None}
    n = number(value)
    return {"kind": "finite" if n is not None else "unknown", "bytes": n}


def properties(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def kib_fields(text, names):
    out = dict.fromkeys(names)
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key in out:
            match = re.fullmatch(r"\s*([0-9]+)\s+kB\s*", value)
            n = number(match.group(1)) if match else None
            out[key] = n * 1024 if n is not None and n <= (2**63-1)//1024 else None
    return out


def events(text):
    result = dict.fromkeys(("oom", "oom_kill", "oom_group_kill"))
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in result:
            result[parts[0]] = number(parts[1])
    return result


def read_text(path):
    try:
        # All supported files are small pseudo-files; bound reads.
        with path.open(encoding="utf-8") as f:
            text = f.read(65537)
        return text if len(text) <= 65536 else ""
    except (OSError, UnicodeError):
        return ""


def show(unit):
    try:
        raw = subprocess.run(
            ["systemctl", "show", unit, "--property=" + ",".join(PROPS)],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {}
    return properties(raw)


def cgroup_path(root, value):
    if not value or not value.startswith("/") or value == "/":
        return None
    try:
        candidate = (root / value.lstrip("/")).resolve()
        return candidate if candidate.is_relative_to(root.resolve()) else None
    except (OSError, RuntimeError, ValueError):
        return None


def identity(p):
    return tuple(p.get(k) for k in ("MainPID", "ActiveEnterTimestampMonotonic", "ControlGroup", "ActiveState"))


def sample_unit(unit, *, show_fn=show, read_fn=read_text,
                proc_root=Path("/proc"), cgroup_root=Path("/sys/fs/cgroup")):
    p = show_fn(unit)
    pid = number(p.get("MainPID"))
    current = number(p.get("MemoryCurrent"))
    own = limit(p.get("MemoryMax"))
    effective = limit(p.get("EffectiveMemoryMax"))
    rss = kib_fields("", ("VmRSS", "RssAnon"))
    oom = events("")
    cg_inode = None
    cg = cgroup_path(cgroup_root, p.get("ControlGroup"))
    if pid and p.get("ActiveState") == "active":
        rss = kib_fields(read_fn(proc_root / str(pid) / "status"), tuple(rss))
        if cg is not None:
            try:
                before = cg.stat().st_ino
                oom = events(read_fn(cg / "memory.events"))
                if cg.stat().st_ino == before:
                    cg_inode = before
                else:
                    oom = events("")
            except OSError:
                oom = events("")
    # A restart during sampling invalidates the combined observation.
    stable = bool(p) and identity(p) == identity(show_fn(unit))
    if not stable:
        current, pid, cg_inode = None, None, None
        own = effective = limit(None)
        rss, oom = kib_fields("", tuple(rss)), events("")
    return {
        "sampled_at": datetime.now(timezone.utc).isoformat(),
        "unit_name": unit,
        "sample_status": "stable" if stable else "unknown_or_changed",
        "active_state": p.get("ActiveState") if stable else None,
        "main_pid": pid,
        "restart_count": number(p.get("NRestarts")) if stable else None,
        "active_enter_monotonic_us": number(p.get("ActiveEnterTimestampMonotonic")) if stable else None,
        "memory_current_bytes": current,
        "memory_max": own,
        "effective_memory_max": effective,
        "rss_bytes": rss["VmRSS"],
        "rss_anon_bytes": rss["RssAnon"],
        "cgroup": p.get("ControlGroup") if stable else None,
        "cgroup_inode": cg_inode,
        "cgroup_memory_events": oom,
    }


def snapshot():
    return {
        "sampled_at": datetime.now(timezone.utc).isoformat(),
        "host_memory_bytes": kib_fields(
            read_text(Path("/proc/meminfo")),
            ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"),
        ),
        "boot_id": read_text(Path("/proc/sys/kernel/random/boot_id")).strip() or None,
        "services": [sample_unit(unit) for unit in UNITS],
    }


if __name__ == "__main__":
    print(json.dumps(snapshot(), indent=2))
