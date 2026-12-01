"""JARVIS desktop supervisor and system-tray application for Windows.

The tray app is a thin, safe wrapper around the existing FastAPI backend:
it starts ``start.py --no-browser`` as a child process, watches ``/healthz``
and ``/api/owner/status`` for the real assistant state, restarts the backend
if it crashes, exposes an emergency lock, and can register itself to start
with Windows.

It never records audio itself and never bypasses the owner gateway; every
action still goes through the backend's normal authorization path.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "desktop.log"

STATES = ("INITIALIZING", "READY", "LOCKED", "ERROR", "STOPPED")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "JARVIS"
DEFAULT_PORT = 8000

log = logging.getLogger("jarvis.desktop")


# ------------------------------------------------------------------ helpers
def base_url(port: int = DEFAULT_PORT) -> str:
    return f"http://127.0.0.1:{int(port)}"


def _get_json(url: str, timeout: float = 2.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _post_json(url: str, payload: Any = None, timeout: float = 4.0) -> dict:
    data = json.dumps(payload if payload is not None else {}).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def fetch_status(base: str) -> Optional[dict]:
    try:
        return _get_json(f"{base}/api/status")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def fetch_owner(base: str) -> Optional[dict]:
    try:
        return _get_json(f"{base}/api/owner/status")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def classify_state(status: Optional[dict], owner: Optional[dict]) -> str:
    """Map real backend responses to the tray's visible state."""
    if not status:
        return "ERROR"
    if owner and owner.get("locked"):
        return "LOCKED"
    return "READY"


def is_healthy(base: str, timeout: float = 1.5) -> bool:
    try:
        _get_json(f"{base}/healthz", timeout=timeout)
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def wait_until_ready(base: str, timeout: float = 90.0, interval: float = 1.0,
                     probe: Callable[[str], bool] = is_healthy) -> bool:
    deadline = time.time() + max(1.0, timeout)
    while time.time() < deadline:
        if probe(base):
            return True
        time.sleep(max(0.05, interval))
    return probe(base)


def backend_command(python: Path | str, port: int = DEFAULT_PORT,
                    no_voice: bool = False) -> list[str]:
    command = [str(python), str(ROOT / "start.py"), "--no-browser",
               "--port", str(int(port))]
    if no_voice:
        command.append("--no-voice")
    return command


def tray_entry() -> Path:
    return ROOT / "desktop" / "jarvis_tray.py"


def autostart_command(pythonw_path: str | Path) -> str:
    return f'"{pythonw_path}" "{tray_entry()}" --minimized'


def version_tuple(text: str) -> tuple[int, ...]:
    numbers: list[int] = []
    part = ""
    for char in str(text or "").lstrip("vV"):
        if char.isdigit():
            part += char
        elif part:
            numbers.append(int(part))
            part = ""
    if part:
        numbers.append(int(part))
    return tuple(numbers)


def is_newer(latest: str, current: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def _should_restart(restarts: list[float], now: float,
                    max_restarts: int = 3, window: float = 600.0) -> bool:
    recent = [stamp for stamp in restarts if now - stamp <= window]
    return len(recent) < max_restarts


# ------------------------------------------------------------------ autostart
def install_autostart(command: Optional[str] = None, key: str = RUN_KEY,
                      name: str = AUTOSTART_NAME) -> str:
    import winreg

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    executable = str(pythonw if pythonw.exists() else sys.executable)
    value = command or autostart_command(executable)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                        winreg.KEY_SET_VALUE) as handle:
        winreg.SetValueEx(handle, name, 0, winreg.REG_SZ, value)
    return value


def remove_autostart(key: str = RUN_KEY, name: str = AUTOSTART_NAME) -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                            winreg.KEY_SET_VALUE) as handle:
            winreg.DeleteValue(handle, name)
    except FileNotFoundError:
        pass


def autostart_enabled(key: str = RUN_KEY, name: str = AUTOSTART_NAME) -> bool:
    if os.name != "nt":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            winreg.QueryValueEx(handle, name)
            return True
    except FileNotFoundError:
        return False


# ------------------------------------------------------------------ instance
def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool,
                                      ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    return kernel32


class InstanceLock:
    """Single-instance guard: a named mutex on Windows, a lock file elsewhere."""

    def __init__(self, name: str = "JARVIS-desktop") -> None:
        self.name = name
        self._handle: Any = None
        self._path = Path(tempfile.gettempdir()) / f"{name}.lock"

    def acquire(self) -> bool:
        if os.name == "nt":
            kernel32 = _kernel32()
            self._handle = kernel32.CreateMutexW(None, False, self.name)
            already = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
            if already and self._handle:
                kernel32.CloseHandle(self._handle)
                self._handle = None
            return not already
        try:
            fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            return False

    def release(self) -> None:
        if os.name == "nt":
            if self._handle:
                _kernel32().CloseHandle(self._handle)
                self._handle = None
            return
        try:
            self._path.unlink()
        except FileNotFoundError:
            pass


# ------------------------------------------------------------------ supervisor
class Supervisor:
    """Runs the backend as a child process and exposes its real state."""

    def __init__(self, port: int = DEFAULT_PORT, no_voice: bool = False,
                 max_restarts: int = 3,
                 on_change: Optional[Callable[[str], None]] = None) -> None:
        self.port = int(port)
        self.base = base_url(self.port)
        self.no_voice = no_voice
        self.max_restarts = max_restarts
        self.on_change = on_change
        self.process: Optional[subprocess.Popen] = None
        self.state = "STOPPED"
        self._restarts: list[float] = []
        self._lock = threading.RLock()

    def _set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        log.info("state -> %s", state)
        if self.on_change:
            try:
                self.on_change(state)
            except Exception:
                log.debug("state callback failed", exc_info=True)

    def start(self) -> bool:
        self._set_state("INITIALIZING")
        if is_healthy(self.base):
            self._set_state(classify_state(fetch_status(self.base),
                                           fetch_owner(self.base)))
            return True
        command = backend_command(sys.executable, self.port, self.no_voice)
        log.info("starting backend: %s", " ".join(command))
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        with self._lock:
            self.process = subprocess.Popen(
                command, cwd=str(ROOT), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=flags)
        if wait_until_ready(self.base, timeout=90.0):
            self.refresh()
            return True
        self._set_state("ERROR")
        return False

    def refresh(self) -> str:
        status = fetch_status(self.base)
        owner = fetch_owner(self.base)
        state = classify_state(status, owner)
        if state == "ERROR" and self.process and self.process.poll() is not None:
            if self._restart_allowed():
                log.warning("backend exited; restarting")
                self._restarts.append(time.time())
                self.process = None
                self.start()
                return self.state
        self._set_state(state)
        return state

    def _restart_allowed(self) -> bool:
        return _should_restart(self._restarts, time.time(), self.max_restarts)

    def restart(self) -> bool:
        self.stop()
        self._restarts.append(time.time())
        return self.start()

    def stop(self) -> None:
        with self._lock:
            if self.process and self.process.poll() is None:
                try:
                    self.process.terminate()
                    self.process.wait(timeout=10)
                except Exception:
                    try:
                        self.process.kill()
                    except Exception:
                        pass
            self.process = None
        self._set_state("STOPPED")

    def emergency_stop(self) -> bool:
        """Lock JARVIS from the laptop; requires a loopback request."""
        try:
            _post_json(f"{self.base}/api/owner/lock?reason=desktop_emergency_stop")
            self._set_state("LOCKED")
            return True
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log.warning("emergency stop failed: %s", exc)
            return False

    def open_hud(self) -> None:
        webbrowser.open(self.base)

    def open_logs(self) -> None:
        try:
            os.startfile(str(LOG_DIR))  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            log.info("logs live in %s", LOG_DIR)

    def diagnostics(self) -> dict:
        pid = self.process.pid if self.process else None
        return {"state": self.state, "port": self.port, "pid": pid,
                "base": self.base, "log": str(LOG_FILE),
                "restarts": len(self._restarts)}


# ------------------------------------------------------------------ tray
def _icon_image():
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    image = Image.new("RGBA", (64, 64), (6, 12, 20, 255))
    draw = ImageDraw.Draw(image)
    draw.ellipse((8, 8, 56, 56), outline=(80, 220, 255, 255), width=4)
    draw.ellipse((22, 22, 42, 42), fill=(80, 220, 255, 255))
    return image


def run_tray(supervisor: Supervisor) -> None:
    import pystray

    image = _icon_image()
    if image is None:
        raise ImportError("Pillow is required for the tray icon "
                          "(pip install -r desktop/requirements.txt).")
    stop_event = threading.Event()

    def open_hud(_icon=None, _item=None) -> None:
        supervisor.open_hud()

    def emergency(_icon=None, _item=None) -> None:
        supervisor.emergency_stop()

    def restart(_icon=None, _item=None) -> None:
        threading.Thread(target=supervisor.restart, daemon=True).start()

    def toggle_startup(icon=None, _item=None) -> None:
        if autostart_enabled():
            remove_autostart()
        else:
            install_autostart()
        if icon is not None:
            icon.update_menu()

    def quit_app(icon=None, _item=None) -> None:
        stop_event.set()
        supervisor.stop()
        if icon is not None:
            icon.stop()

    def state_text(_item=None) -> str:
        return f"State: {supervisor.state}"

    menu = pystray.Menu(
        pystray.MenuItem("Open JARVIS HUD", open_hud, default=True),
        pystray.MenuItem(state_text, None, enabled=False),
        pystray.MenuItem("Emergency stop (lock)", emergency),
        pystray.MenuItem("Restart JARVIS", restart),
        pystray.MenuItem("Open logs", lambda: supervisor.open_logs()),
        pystray.MenuItem("Start with Windows", toggle_startup,
                         checked=lambda _item: autostart_enabled()),
        pystray.MenuItem("Quit", quit_app),
    )
    icon = pystray.Icon("jarvis", image, "JARVIS", menu)

    def watchdog() -> None:
        while not stop_event.is_set():
            try:
                supervisor.refresh()
                icon.update_menu()
            except Exception:
                log.debug("watchdog error", exc_info=True)
            stop_event.wait(5.0)

    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=supervisor.start, daemon=True).start()
    icon.run()
    stop_event.set()
    supervisor.stop()


def run_console(supervisor: Supervisor) -> None:
    print("JARVIS desktop is running in console mode (install the tray extras "
          "for the icon: pip install -r desktop/requirements.txt).")
    print("Press Ctrl+C to stop. Opening the HUD at", supervisor.base)
    supervisor.open_hud()
    try:
        while True:
            supervisor.refresh()
            print(f"[{time.strftime('%H:%M:%S')}] {supervisor.state}")
            time.sleep(10)
    except KeyboardInterrupt:
        pass
    finally:
        supervisor.stop()


# ------------------------------------------------------------------ main
def check_update(owner: str = "Monish03905",
                 repo: str = "jarvis-voice-assistant") -> Optional[str]:
    url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    request = urllib.request.Request(url, headers={
        "User-Agent": "JARVIS-desktop",
        "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
        return str(data.get("tag_name") or "")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def main(argv: Optional[list[str]] = None) -> int:
    import config as cfg

    parser = argparse.ArgumentParser(description="JARVIS desktop shell")
    parser.add_argument("--port", type=int, default=cfg.PORT)
    parser.add_argument("--no-voice", action="store_true")
    parser.add_argument("--minimized", action="store_true",
                        help="do not open the HUD on launch")
    parser.add_argument("--console", action="store_true",
                        help="run without the tray icon")
    parser.add_argument("--status", action="store_true",
                        help="print the current state as JSON and exit")
    parser.add_argument("--install-autostart", action="store_true")
    parser.add_argument("--remove-autostart", action="store_true")
    parser.add_argument("--check-update", action="store_true")
    args = parser.parse_args(argv)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)])

    if args.install_autostart:
        print("Registered to start with Windows:", install_autostart())
        return 0
    if args.remove_autostart:
        remove_autostart()
        print("Removed the Windows startup entry.")
        return 0
    if args.check_update:
        latest = check_update()
        if not latest:
            print("Could not reach GitHub; try again later.")
            return 1
        print(f"Installed {cfg.VERSION}; latest release {latest}; "
              f"update {'available' if is_newer(latest, cfg.VERSION) else 'not needed'}.")
        return 0

    lock = InstanceLock(f"JARVIS-desktop-{args.port}")
    if not lock.acquire():
        print("JARVIS desktop is already running; opening the HUD.")
        webbrowser.open(base_url(args.port))
        return 0

    supervisor = Supervisor(port=args.port, no_voice=args.no_voice,
                            on_change=lambda state: log.info("state=%s", state))
    if args.status:
        supervisor.refresh()
        print(json.dumps(supervisor.diagnostics(), indent=2))
        lock.release()
        return 0

    if not args.minimized:
        threading.Thread(target=supervisor.open_hud, daemon=True).start()
    try:
        if args.console:
            run_console(supervisor)
        else:
            try:
                run_tray(supervisor)
            except ImportError as exc:
                print(exc)
                run_console(supervisor)
    finally:
        supervisor.stop()
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
