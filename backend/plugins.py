"""Plugin discovery with manifests, permission labels and isolated failures.

A plugin is either a legacy single file (``backend/skills/plugins/foo.py`` with
an ``ACTIONS`` dict) or a folder with ``manifest.json`` + ``main.py``::

    {"name": "weather-extra", "version": "1.0.0", "description": "...",
     "entry": "main.py", "permissions": ["internet"],
     "actions": {"weather_extra": "Extra forecast sources"}}

Plugins are trusted local code installed by the owner; the manifest makes their
permissions visible in the HUD and one broken plugin never takes down the rest.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent / "skills" / "plugins"
ALLOWED_PERMISSIONS = {
    "internet", "files", "apps", "browser", "email", "home", "system", "voice",
}
_NAME = re.compile(r"[A-Za-z0-9 _.-]{1,64}")


@dataclass
class Plugin:
    key: str
    name: str
    version: str
    description: str
    permissions: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    status: str = "ready"
    error: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


_cache: tuple[float, list[Plugin], dict[str, Callable[[dict], Any]]] | None = None


def _folder_mtime() -> float:
    if not PLUGIN_DIR.exists():
        return 0.0
    stamp = PLUGIN_DIR.stat().st_mtime
    for path in PLUGIN_DIR.rglob("*"):
        try:
            stamp = max(stamp, path.stat().st_mtime)
        except OSError:
            continue
    return stamp


def _validate_manifest(data: Any) -> dict:
    if not isinstance(data, dict):
        raise ValueError("manifest must be a JSON object")
    name = str(data.get("name") or "").strip()
    if not _NAME.fullmatch(name):
        raise ValueError("manifest name must be 1-64 safe characters")
    permissions = data.get("permissions") or []
    if not isinstance(permissions, list):
        raise ValueError("permissions must be a list")
    unknown = sorted({str(p).lower() for p in permissions} - ALLOWED_PERMISSIONS)
    if unknown:
        raise ValueError(f"unknown permissions: {', '.join(unknown)}")
    actions = data.get("actions") or {}
    if not isinstance(actions, dict):
        raise ValueError("actions must be an object of name -> description")
    entry = str(data.get("entry") or "main.py")
    if "/" in entry or "\\" in entry or entry.startswith("."):
        raise ValueError("entry must be a file inside the plugin folder")
    return {
        "name": name,
        "version": str(data.get("version") or "0.0.0")[:24],
        "description": str(data.get("description") or "")[:240],
        "permissions": sorted({str(p).lower() for p in permissions}),
        "actions": {str(k): str(v)[:160] for k, v in actions.items()},
        "entry": entry,
    }


def _load_module(path: Path, key: str):
    spec = importlib.util.spec_from_file_location(f"jarvis_plugin_{key}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _candidates() -> list[tuple[Path, Optional[Path]]]:
    """(python entry, manifest) pairs found in the plugin folder."""
    if not PLUGIN_DIR.exists():
        return []
    found: list[tuple[Path, Optional[Path]]] = []
    for path in sorted(PLUGIN_DIR.iterdir()):
        if path.name.startswith((".", "_")):
            continue
        if path.is_file() and path.suffix == ".py":
            sidecar = path.with_suffix(".json")
            found.append((path, sidecar if sidecar.exists() else None))
        elif path.is_dir() and (path / "manifest.json").exists():
            try:
                data = _validate_manifest(json.loads((path / "manifest.json").read_text("utf-8")))
            except Exception as exc:
                log.warning("plugin manifest %s: %s", path.name, exc)
                found.append((path / "manifest.invalid", path / "manifest.json"))
                continue
            found.append((path / data["entry"], path / "manifest.json"))
    return found


def _scan() -> tuple[list[Plugin], dict[str, Callable[[dict], Any]]]:
    plugins: list[Plugin] = []
    actions: dict[str, Callable[[dict], Any]] = {}
    for entry, manifest_path in _candidates():
        key = entry.stem if entry.name != "manifest.invalid" else entry.parent.name
        info = Plugin(key=key, name=key, version="legacy", description="",
                      permissions=["system"], actions=[])
        if manifest_path and entry.name == "manifest.invalid":
            info.status, info.error = "invalid", f"invalid manifest.json in {entry.parent.name}"
            plugins.append(info)
            continue
        if manifest_path:
            try:
                data = _validate_manifest(json.loads(manifest_path.read_text("utf-8")))
            except Exception as exc:
                info.status, info.error = "invalid", str(exc)[:300]
                plugins.append(info)
                continue
            info = Plugin(key=key, name=data["name"], version=data["version"],
                          description=data["description"],
                          permissions=data["permissions"],
                          actions=list(data["actions"]))
        if not entry.exists():
            info.status, info.error = "invalid", f"missing entry {entry.name}"
            plugins.append(info)
            continue
        try:
            module = _load_module(entry, key)
        except Exception as exc:
            info.status, info.error = "error", str(exc)[:300]
            log.warning("plugin %s failed: %s", entry.name, exc)
            plugins.append(info)
            continue
        exposed = getattr(module, "ACTIONS", {})
        if not isinstance(exposed, dict):
            info.status, info.error = "invalid", "ACTIONS must be a dict"
            plugins.append(info)
            continue
        loaded = [name for name, func in exposed.items() if callable(func)]
        for name in loaded:
            actions[name] = exposed[name]
        info.actions = sorted(set(info.actions) | set(loaded))
        plugins.append(info)
    return plugins, actions


def discover(refresh: bool = False) -> list[Plugin]:
    global _cache
    stamp = _folder_mtime()
    if not refresh and _cache and _cache[0] == stamp:
        return _cache[1]
    plugins, actions = _scan()
    _cache = (stamp, plugins, actions)
    return plugins


def load_actions() -> dict[str, Callable[[dict], Any]]:
    global _cache
    stamp = _folder_mtime()
    if _cache and _cache[0] == stamp:
        return _cache[2]
    _scan()
    return _cache[2] if _cache else {}


def summary() -> dict:
    plugins = discover(refresh=True)
    return {
        "folder": str(PLUGIN_DIR),
        "plugins": [item.as_dict() for item in plugins],
        "actions": sorted(load_actions()),
        "ready": sum(1 for item in plugins if item.status == "ready"),
        "broken": sum(1 for item in plugins if item.status != "ready"),
    }
