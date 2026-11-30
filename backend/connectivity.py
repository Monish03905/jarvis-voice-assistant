"""Internet reachability probe used to decide offline mode.

The probe avoids DNS and HTTP: a raw TCP connect to the public resolvers is
enough to tell whether cloud providers (and Edge TTS) are worth trying.
Results are cached so a dead network never stalls normal command handling.
"""

from __future__ import annotations

import socket
import threading
import time

import config as cfg

_PROBES = (("1.1.1.1", 53), ("8.8.8.8", 53))
_TTL_SECONDS = 30.0
_TIMEOUT = 1.2

_lock = threading.Lock()
_state = {"ts": 0.0, "online": True}


def is_online(force: bool = False) -> bool:
    """Return True when the internet looks reachable. Cached for 30 s."""
    now = time.time()
    with _lock:
        if not force and now - _state["ts"] < _TTL_SECONDS:
            return bool(_state["online"])
    online = False
    for host, port in _PROBES:
        try:
            with socket.create_connection((host, port), timeout=_TIMEOUT):
                online = True
                break
        except OSError:
            continue
    with _lock:
        _state["ts"] = time.time()
        _state["online"] = online
    return online


def offline_active() -> bool:
    """OFFLINE_MODE=on forces offline; auto follows the probe; off disables."""
    mode = (cfg.OFFLINE_MODE or "auto").lower()
    if mode == "on":
        return True
    if mode == "off":
        return False
    return not is_online()


def reset_cache() -> None:
    with _lock:
        _state["ts"] = 0.0
