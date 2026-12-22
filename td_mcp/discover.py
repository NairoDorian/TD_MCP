"""Multi-instance TD discovery (twozero_td_mcp + live instance registry).

Probes candidate hosts/ports (defaulting to a no-op probe for pure tests, or
``http_probe`` for live loopback discovery) and optionally merges ports from
the bridge's live registry file (``~/.td_mcp/instances.json`` or
``$TD_MCP_HOME/instances.json``).
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Callable, Dict, List, Optional

# Ports used across the TD MCP ecosystem (Embody 9870, johnsabath 9988,
# pantani/touch-mcp 9980, superdwayne 8053, twozero 40404, td-mcp http 8765).
KNOWN_PORTS = [9980, 9988, 9870, 8053, 40404, 8765]
DEFAULT_HOSTS = ["127.0.0.1", "localhost"]


def registry_path() -> str:
    """Return path to the bridge's live instance registry JSON file."""
    base = os.environ.get("TD_MCP_HOME") or os.path.join(os.path.expanduser("~"), ".td_mcp")
    return os.path.join(base, "instances.json")


def read_registry(path: Optional[str] = None) -> List[Dict]:
    """Read live instance records from ``instances.json`` (returns [] on error)."""
    fp = path or registry_path()
    try:
        with open(fp, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        items = list(data.values())
    elif isinstance(data, list):
        items = data
    else:
        return []
    out: List[Dict] = []
    for item in items:
        if isinstance(item, dict) and item.get("port"):
            out.append(dict(item))
    return out


def http_probe(host: str, port: int, timeout: float = 0.35) -> Optional[Dict]:
    """Loopback HTTP GET ``/api/status`` probe (no bearer token required)."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    url = f"http://{host}:{int(port)}/api/status"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("ok"):
            return data
    except Exception:  # noqa: BLE001
        return None
    return None


def _default_probe(host: str, port: int, timeout: float) -> Optional[Dict]:
    """No-op probe (no network). Override with ``http_probe`` for live use."""
    return None


def discover_instances(hosts: Optional[List[str]] = None,
                       ports: Optional[List[int]] = None,
                       probe: Callable[[str, int, float], Optional[Dict]] = _default_probe,
                       timeout: float = 0.2,
                       include_registry: bool = False,
                       registry_file: Optional[str] = None) -> List[Dict]:
    """Return reachable bridge instances, deduplicated by ``(host, port)``."""
    base_hosts = list(hosts or DEFAULT_HOSTS)
    base_ports = list(ports or sorted(set(KNOWN_PORTS)))
    candidates: List[tuple[str, int]] = []
    seen = set()
    reg_by_hp: Dict[tuple[str, int], Dict] = {}

    if include_registry:
        for entry in read_registry(registry_file):
            rh = str(entry.get("host") or "127.0.0.1")
            try:
                rp = int(entry["port"])
            except (TypeError, ValueError):
                continue
            key = (rh, rp)
            reg_by_hp[key] = entry
            if key not in seen:
                seen.add(key)
                candidates.append(key)

    for host in base_hosts:
        for port in base_ports:
            key = (host, int(port))
            if key not in seen:
                seen.add(key)
                candidates.append(key)

    found: List[Dict] = []
    for host, port in candidates:
        info = probe(host, port, timeout)
        if info is not None:
            merged = dict(info)
            reg = reg_by_hp.get((host, port))
            if reg:
                merged.setdefault("project", reg.get("project"))
                merged.setdefault("td_build", reg.get("td_build"))
                merged.setdefault("pid", reg.get("pid"))
            found.append({"host": host, "port": port, "info": merged})
    return found


def pick_instance(instances: List[Dict], prefer_port: Optional[int] = None) -> Optional[Dict]:
    """Choose a target instance: prefer ``prefer_port`` if present, else the
    first discovered (stable ordering)."""
    if not instances:
        return None
    if prefer_port is not None:
        for inst in instances:
            if inst["port"] == prefer_port:
                return inst
    return instances[0]
