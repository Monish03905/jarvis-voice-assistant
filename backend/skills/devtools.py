"""Developer automation with an allowlist, project backups and rollback.

There is deliberately no free-form shell. Every command is built from a
fixed template, runs without a shell, inside an allowed project folder, with
a timeout. Git push and dependency installs stay disabled unless the owner
enables them in config.
"""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Optional

import config as cfg
from backend.skills import security

_SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "data", "logs",
    "dist", "build", ".next", ".cache", ".pytest_cache", ".mypy_cache",
}
_MAX_FILE_MB = 50


def _project(raw: str | None) -> Path:
    root = security.safe_path(raw or ".")
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a folder")
    return root


def _python(root: Path) -> str:
    for candidate in (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
        root / "venv" / "Scripts" / "python.exe",
        root / "venv" / "bin" / "python",
    ):
        if candidate.exists():
            return str(candidate)
    return shutil.which("python") or "python"


def _npm() -> Optional[str]:
    return shutil.which("npm.cmd") or shutil.which("npm")


def _run(root: Path, command: list[str], timeout: int | None = None) -> dict:
    timeout = timeout or cfg.DEV_COMMAND_TIMEOUT
    try:
        proc = subprocess.run(
            command,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        return {
            "ok": proc.returncode == 0,
            "code": proc.returncode,
            "command": " ".join(command),
            "output": security.redact(output.strip())[:6000],
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "command": " ".join(command),
                "output": f"Timed out after {timeout}s."}
    except FileNotFoundError:
        return {"ok": False, "code": -1, "command": " ".join(command),
                "output": f"{command[0]} is not installed."}


def _format(result: dict) -> str:
    head = "Done" if result["ok"] else "Failed"
    return f"{head} ({result['command']}, exit {result['code']}).\n{result['output'] or 'No output.'}"


def is_git(root: Path) -> bool:
    return (root / ".git").exists()


def git(root: str | None, action: str = "status", message: str = "") -> str:
    project = _project(root)
    if not is_git(project):
        return f"{project} is not a git repository."
    action = (action or "status").lower()
    if action == "status":
        return _format(_run(project, ["git", "status", "--short", "--branch"]))
    if action == "diff":
        return _format(_run(project, ["git", "diff", "--stat"]))
    if action == "log":
        return _format(_run(project, ["git", "log", "--oneline", "-n", "10"]))
    if action == "add":
        return _format(_run(project, ["git", "add", "-A"]))
    if action == "commit":
        if not message.strip():
            return "I need a commit message, Sir."
        return _format(_run(project, ["git", "commit", "-m", message.strip()[:500]]))
    if action == "push":
        if not cfg.ALLOW_GIT_PUSH:
            return "Pushing is disabled in config (ALLOW_GIT_PUSH=false), Sir."
        return _format(_run(project, ["git", "push"]))
    return "Unknown git action. Use status, diff, log, add, commit or push."


def python_for(root: str | None = None) -> str:
    """Interpreter that should run this project's tooling."""
    return _python(Path(root) if root else Path("."))


def test_result(root: str | None = None, runner: str = "auto",
                python: str | None = None) -> dict:
    project = _project(root)
    interpreter = python or _python(project)
    runner = (runner or "auto").lower()
    has_tests = (project / "tests").is_dir()
    if runner in {"auto", "unittest"} and has_tests:
        return _run(project, [interpreter, "-m", "unittest", "discover", "-s", "tests"])
    if runner in {"auto", "pytest"}:
        return _run(project, [interpreter, "-m", "pytest", "-q"])
    return {"ok": False, "code": -1, "command": runner,
            "output": "Unknown test runner."}


def run_tests(root: str | None = None, runner: str = "auto") -> str:
    return _format(test_result(root, runner))


def build(root: str | None = None) -> str:
    project = _project(root)
    if (project / "package.json").exists() and _npm():
        return _format(_run(project, [_npm(), "run", "build"]))
    return _format(_run(project, [_python(project), "-m", "compileall", "-q", "."]))


def lint(root: str | None = None) -> str:
    project = _project(root)
    if (project / "package.json").exists() and _npm():
        return _format(_run(project, [_npm(), "run", "lint"]))
    for args in (["-m", "ruff", "check", "."], ["-m", "flake8", "."]):
        result = _run(project, [_python(project), *args], timeout=120)
        if result["code"] != -1 and "No module named" not in result["output"]:
            return _format(result)
    return "No linter is installed for this project, Sir."


def install_deps(root: str | None = None) -> str:
    if not cfg.ALLOW_DEPENDENCY_INSTALL:
        return "Dependency installs are disabled in config (ALLOW_DEPENDENCY_INSTALL=false), Sir."
    project = _project(root)
    requirements = project / "requirements.txt"
    if requirements.exists():
        return _format(_run(project, [_python(project), "-m", "pip", "install", "-r", "requirements.txt"], timeout=600))
    if (project / "package.json").exists() and _npm():
        return _format(_run(project, [_npm(), "install"], timeout=600))
    return "I did not find requirements.txt or package.json."


def project_summary(root: str | None = None) -> str:
    project = _project(root)
    files = 0
    size = 0
    for path in project.rglob("*"):
        if any(part in _SKIP_DIRS for part in path.relative_to(project).parts):
            continue
        if path.is_file():
            files += 1
            try:
                size += path.stat().st_size
            except OSError:
                pass
    git_state = ""
    if is_git(project):
        result = _run(project, ["git", "rev-parse", "--abbrev-ref", "HEAD"])
        git_state = f" Branch {result['output']}." if result["ok"] else ""
    return (f"{project.name}: {files} files, {size / 1e6:.1f} MB.{git_state}"
            f" Tests: {'yes' if (project / 'tests').is_dir() else 'no'}.")


def _backup_dir() -> Path:
    folder = Path(cfg.DATA_DIR) / "backups" / "projects"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _backup(root: str | None = None, label: str = "") -> tuple[Path, int]:
    project = _project(root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = re_safe(label)
    target = _backup_dir() / f"{project.name}-{stamp}{'-' + suffix if suffix else ''}.zip"
    added = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in project.rglob("*"):
            rel = path.relative_to(project)
            if any(part in _SKIP_DIRS for part in rel.parts):
                continue
            if not path.is_file():
                continue
            try:
                if path.stat().st_size > _MAX_FILE_MB * 1_000_000:
                    continue
            except OSError:
                continue
            archive.write(path, rel)
            added += 1
    return target, added


def backup_archive(root: str | None = None, label: str = "") -> Path:
    """Zip a project and return the archive path (no audit, for pipelines)."""
    target, _ = _backup(root, label)
    return target


def backup_project(root: str | None = None, label: str = "") -> str:
    target, added = _backup(root, label)
    security.audit("backup_project", "low", target=str(target), channel="local",
                   detail={"files": added})
    return f"Backed up {added} files from {_project(root).name} to {target}."


def re_safe(value: str) -> str:
    clean = "".join(ch for ch in (value or "") if ch.isalnum() or ch in "-_")
    return clean[:40]


def list_backups() -> str:
    folder = _backup_dir()
    files = sorted(folder.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return "No project backups yet, Sir."
    lines = [f"{p.name} ({p.stat().st_size / 1e6:.1f} MB)" for p in files[:15]]
    return "Project backups:\n" + "\n".join(lines)


def restore_backup(name: str, root: str | None = None) -> str:
    folder = _backup_dir().resolve()
    raw = Path(name)
    target_zip = raw if raw.is_absolute() else folder / raw
    target_zip = target_zip.resolve()
    if folder not in target_zip.parents or not target_zip.exists():
        return "That backup is not in the project backup folder, Sir."
    project = _project(root)
    restored = 0
    with zipfile.ZipFile(target_zip) as archive:
        for member in archive.namelist():
            destination = (project / member).resolve()
            if project != destination and project not in destination.parents:
                return f"Refusing to restore {member}: it escapes {project}."
        archive.extractall(project)
        restored = len(archive.namelist())
    security.audit("restore_project", "critical", target=str(target_zip), channel="local",
                   detail={"files": restored, "project": str(project)})
    return f"Restored {restored} files from {target_zip.name} into {project}."
