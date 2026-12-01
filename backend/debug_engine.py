"""Debugging and automated-testing engine.

Runs a project's test suite, turns raw unittest/pytest output into a
structured diagnosis (failing case, error type, location, fix hint, code
snippet), and can optionally repair a project with whole-file edits. Repairs
only touch the target project, are backed up first, and are rolled back when
the suite is still red. JARVIS's own source is refused; that is the
self-evolution flow.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import config as cfg
from backend import db
from backend.agents import extract_json
from backend.brain import brain
from backend.skills import devtools, security

log = logging.getLogger(__name__)

Chat = Callable[..., str]
Tester = Callable[[Path], dict]

_BLOCKED_PARTS = {".git", ".venv", "venv", "node_modules", "__pycache__",
                  "dist", "build", "data", "logs"}
_BLOCKED_NAMES = {".env"}
_MAX_FILE_KB = max(cfg.EVOLUTION_MAX_FILE_KB, 200)

_UNITTEST_HEAD = re.compile(
    r"^={10,}\s*\n(FAIL|ERROR): (.+?) \((.+?)\)\s*$", re.M)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in [\d.]+s", re.M)
_UNITTEST_FINAL = re.compile(r"^(OK|FAILED)\b(.*)$", re.M)
_PYTEST_FAIL = re.compile(r"^(FAILED|ERROR) (\S+)(?: - (.*))?$", re.M)
_PYTEST_SUMMARY = re.compile(
    r"^=*\s*((?:\d+ (?:passed|failed|errors?|skipped)(?:, )?)+).*$", re.M)
_FILE_LINE = re.compile(r'File "([^"]+)", line (\d+)(?:, in (\S+))?')
_ERROR_TYPE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Warning))(?::\s*(.*))?$")
_MISSING_MODULE = re.compile(r"No module named '?([\w.]+)'?")

_FIX_PROMPT = (
    "You are JARVIS's debugging engine. The project's tests fail. Fix the root "
    "cause with whole-file rewrites. Rules: only files inside the project; at "
    "most {max_files} files per round; each under {max_kb} KB; complete "
    "runnable files, no placeholders; never weaken or delete tests to make "
    "them pass. Reply with JSON only: "
    '{{"diagnosis":"<one sentence>","edits":[{{"path":"app.py",'
    '"content":"<entire file>"}}]}}'
)

_CATEGORIES = {
    "import": "A dependency is missing or an import path is wrong.",
    "syntax": "The file does not parse; fix the syntax at the reported line.",
    "reference": "A name or attribute does not exist at runtime.",
    "assertion": "Expected and actual values differ.",
    "value": "A value has an unexpected type, key or index.",
    "timeout": "Something blocked until the test runner timed out.",
    "filesystem": "A file or folder the test expects is missing.",
    "network": "A test reached the network; inject a fake instead.",
    "unknown": "Read the traceback from the bottom up.",
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ------------------------------------------------------------------ parsing
def _classify(kind: str, err_type: str, message: str) -> tuple[str, str]:
    text = f"{err_type} {message}"
    if err_type in {"ModuleNotFoundError", "ImportError"} or "No module named" in text:
        name = _MISSING_MODULE.search(text)
        target = name.group(1) if name else "the module"
        return "import", f"Install or fix {target}; the import fails before any test runs."
    if err_type in {"SyntaxError", "IndentationError", "TabError"}:
        return "syntax", _CATEGORIES["syntax"]
    if err_type in {"AttributeError", "NameError", "UnboundLocalError"}:
        return "reference", _CATEGORIES["reference"]
    if err_type == "AssertionError" or kind == "failure":
        return "assertion", _CATEGORIES["assertion"]
    if err_type in {"TypeError", "ValueError", "KeyError", "IndexError", "StopIteration"}:
        return "value", _CATEGORIES["value"]
    if "timeout" in text.lower() or "timed out" in text.lower():
        return "timeout", _CATEGORIES["timeout"]
    if err_type in {"FileNotFoundError", "NotADirectoryError", "PermissionError", "OSError"}:
        return "filesystem", _CATEGORIES["filesystem"]
    if any(word in text for word in ("ConnectionError", "URLError", "CertificateError",
                                     "socket.timeout", "SSLError")):
        return "network", _CATEGORIES["network"]
    return "unknown", _CATEGORIES["unknown"]


def _block_cases(output: str) -> list[dict]:
    heads = list(_UNITTEST_HEAD.finditer(output))
    cases: list[dict] = []
    for index, head in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(output)
        body = output[head.end():end].lstrip()
        if body.startswith("-"):
            body = body.split("\n", 1)[1] if "\n" in body else ""
        body = re.split(r"\n-{20,}", body, maxsplit=1)[0]
        lines = [line.strip() for line in body.strip().splitlines() if line.strip()]
        location = None
        found = _FILE_LINE.findall(body)
        if found:
            raw, line_no, _func = found[-1]
            location = f"{raw}:{line_no}"
        err_type, message = "", ""
        for line in reversed(lines):
            match = _ERROR_TYPE.match(line)
            if match:
                err_type = match.group(1)
                message = (match.group(2) or "").strip()
                break
        if not message and lines:
            message = lines[-1][:300]
        category, hint = _classify(head.group(1).lower(), err_type, message)
        cases.append({
            "test": head.group(3),
            "kind": head.group(1).lower(),
            "type": err_type or head.group(1).title(),
            "message": message[:400],
            "location": location,
            "category": category,
            "hint": hint,
        })
    return cases


def _pytest_cases(output: str) -> list[dict]:
    cases: list[dict] = []
    for match in _PYTEST_FAIL.finditer(output):
        message = (match.group(3) or "").strip()
        category, hint = _classify(match.group(1).lower(), "", message)
        cases.append({
            "test": match.group(2),
            "kind": match.group(1).lower(),
            "type": match.group(1).title(),
            "message": message[:400],
            "location": None,
            "category": category,
            "hint": hint,
        })
    return cases


def _counts(text: str) -> tuple[int, int, int]:
    values = {"failures": 0, "errors": 0, "skipped": 0}
    for name, number in re.findall(r"(failures|errors|skipped)=(\d+)", text):
        values[name] = int(number)
    for number, name in re.findall(r"(\d+) (failed|passed|errors?|skipped)", text):
        if name.startswith("error"):
            values["errors"] = int(number)
        elif name.startswith("fail"):
            values["failures"] = int(number)
        elif name.startswith("skip"):
            values["skipped"] = int(number)
    return values["failures"], values["errors"], values["skipped"]


def parse_output(output: str, fallback_ok: Optional[bool] = None) -> dict:
    """Turn unittest/pytest output into a structured, classified diagnosis."""
    text = str(output or "")
    cases = _block_cases(text)
    runner = "unittest"
    recognized = bool(cases) or bool(_UNITTEST_RAN.search(text))
    if not recognized:
        cases = _pytest_cases(text)
        runner = "pytest"
        recognized = bool(cases) or bool(_PYTEST_SUMMARY.search(text))
    ran_match = _UNITTEST_RAN.search(text)
    ran = int(ran_match.group(1)) if ran_match else 0
    failures, errors, skipped = _counts(text)
    if cases:
        failures = failures or sum(1 for case in cases if case["kind"] == "failure")
        errors = errors or sum(1 for case in cases if case["kind"] == "error")
    final = _UNITTEST_FINAL.search(text)
    if recognized and final:
        ok = final.group(1) == "OK"
    elif recognized:
        summary = _PYTEST_SUMMARY.findall(text)
        tail = summary[-1] if summary else ""
        ok = bool(tail) and "failed" not in tail and "error" not in tail
    else:
        ok = bool(fallback_ok) if fallback_ok is not None else False
    if not ran:
        ran = failures + errors
    suggestions: list[str] = []
    for case in cases:
        if case["hint"] and case["hint"] not in suggestions:
            suggestions.append(case["hint"])
    if not recognized:
        suggestions.append(
            "No test summary was found. Add a tests/ folder with unittest cases "
            "or run the right test runner; an empty suite proves nothing."
        )
    return {
        "ok": ok,
        "recognized": recognized,
        "runner": runner,
        "ran": ran,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "cases": cases,
        "suggestions": suggestions,
        "output_tail": text[-4000:],
    }


# ------------------------------------------------------------------ snippets
def _snippet(project: Path, location: Optional[str], context: int = 3) -> Optional[dict]:
    if not location:
        return None
    raw, _sep, line_text = location.rpartition(":")
    try:
        line = int(line_text)
    except ValueError:
        return None
    path = Path(raw or "")
    if not raw:
        return None
    if not path.is_absolute():
        path = project / raw
    # Compare against the resolved root: on Windows the caller's path may use
    # an 8.3 short name (e.g. RUNNER~1) that resolve() expands.
    try:
        root = project.resolve()
        path = path.resolve()
    except OSError:
        return None
    if path != root and root not in path.parents:
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    line = max(1, min(line, len(lines)))
    start, end = max(1, line - context), min(len(lines), line + context)
    code = "\n".join(f"{number:>4} | {lines[number - 1]}"
                     for number in range(start, end + 1))
    return {"path": path.relative_to(root).as_posix(), "line": line, "code": code}


def _context(project: Path, limit: int = 40) -> str:
    names: list[str] = []
    try:
        for path in sorted(project.rglob("*")):
            rel = path.relative_to(project)
            if any(part in _BLOCKED_PARTS for part in rel.parts):
                continue
            if path.is_file():
                names.append(rel.as_posix())
            if len(names) >= limit:
                break
    except OSError:
        pass
    return ", ".join(names) if names else "(empty project)"


# ------------------------------------------------------------------ storage
def _row(row: Any) -> dict:
    item = dict(row)
    for field in ("summary", "report"):
        try:
            item[field] = json.loads(item[field]) if item.get(field) else None
        except (json.JSONDecodeError, TypeError):
            item[field] = None
    return item


def run_record(run_id: int) -> Optional[dict]:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM debug_runs WHERE id=?", (run_id,)).fetchone()
        return _row(row) if row else None


def runs(limit: int = 20) -> list[dict]:
    with db.cursor() as c:
        rows = c.execute("SELECT * FROM debug_runs ORDER BY id DESC LIMIT ?",
                         (max(1, limit),)).fetchall()
        return [_row(row) for row in rows]


def _add_run(project: str, kind: str) -> int:
    with db.cursor() as c:
        cur = c.execute(
            "INSERT INTO debug_runs(project,kind,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?)",
            (project, kind, "running", _now(), _now()),
        )
        return int(cur.lastrowid)


def _update_run(run_id: int, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    keys = ", ".join(f"{key}=?" for key in fields)
    with db.cursor() as c:
        c.execute(f"UPDATE debug_runs SET {keys} WHERE id=?",
                  (*fields.values(), run_id))


def _summary(parsed: dict) -> dict:
    return {key: parsed.get(key) for key in
            ("ok", "runner", "ran", "failures", "errors", "skipped", "recognized")}


# ------------------------------------------------------------------ diagnose
def _project(path: Any) -> Path:
    root = security.safe_path(str(path or "."))
    root = root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a folder.")
    return root


def _run_tests(root: Path, tester: Optional[Tester], runner: str = "auto") -> dict:
    run = tester or (lambda path: devtools.test_result(str(path), runner))
    try:
        return run(root) or {"ok": False, "output": "The test runner returned nothing."}
    except Exception as exc:
        log.warning("test run failed: %s", exc)
        return {"ok": False, "code": -1, "output": f"The test runner failed: {exc}"}


def diagnose(project: str = ".", tester: Optional[Tester] = None,
             runner: str = "auto") -> dict:
    """Run the suite and return parsed failures, code snippets and hints."""
    if not cfg.DEBUG_ENABLED:
        raise PermissionError("The debugging engine is disabled (DEBUG_ENABLED=false).")
    root = _project(project)
    result = _run_tests(root, tester, runner)
    output = str(result.get("output") or "")
    parsed = parse_output(output, fallback_ok=bool(result.get("ok")))
    snippets = [snip for snip in (_snippet(root, case["location"])
                                  for case in parsed["cases"][:5]) if snip]
    run_id = _add_run(str(root), "diagnose")
    _update_run(run_id, status="passed" if parsed["ok"] else "failed",
                summary=json.dumps(_summary(parsed)),
                report=json.dumps({**parsed, "snippets": snippets})[:60000])
    security.audit("debug_diagnose", "low",
                   status="ok" if parsed["ok"] else "failed",
                   target=str(root), detail=_summary(parsed))
    return {"passed": parsed["ok"], "project": str(root), "result": parsed,
            "snippets": snippets, "run_id": run_id}


# ------------------------------------------------------------------ repair
def _resolve(project: Path, raw: str) -> Path:
    rel = str(raw or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        raise ValueError(f"'{raw}' is not a relative path.")
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"'{raw}' escapes the project.")
    if any(part in _BLOCKED_PARTS for part in parts[:-1]) \
            or parts[-1] in _BLOCKED_NAMES or parts[-1].startswith(".env"):
        raise ValueError(f"{'/'.join(parts)} is protected.")
    # Resolve the root too; on Windows the caller may pass an 8.3 short path.
    root = project.resolve()
    target = (project / Path(*parts)).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"'{raw}' escapes the project.")
    return target


def _validate_edits(project: Path, edits: Any) -> list[dict]:
    if not isinstance(edits, list) or not edits:
        raise ValueError("The model returned no edits.")
    if len(edits) > cfg.EVOLUTION_MAX_FILES:
        raise ValueError(f"Too many files; the limit is {cfg.EVOLUTION_MAX_FILES}.")
    limit = _MAX_FILE_KB * 1024
    root = project.resolve()
    clean: list[dict] = []
    for raw in edits:
        if not isinstance(raw, dict):
            raise ValueError("Each edit must be an object.")
        target = _resolve(root, raw.get("path", ""))
        content = raw.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Edit for {raw.get('path')} is empty.")
        if len(content.encode("utf-8")) > limit:
            raise ValueError(f"{raw.get('path')} exceeds {_MAX_FILE_KB} KB.")
        exists = target.is_file()
        original = target.read_text(encoding="utf-8", errors="replace") if exists else None
        clean.append({
            "path": target.relative_to(root).as_posix(),
            "content": content,
            "original": original,
            "existed": exists,
        })
    return clean


def _ask_edits(parsed: dict, project: Path,
               chat: Chat) -> tuple[list[dict], str]:
    failure_text = parsed.get("output_tail") or ""
    snippets = [snip for snip in (_snippet(project, case.get("location"))
                                  for case in parsed.get("cases", [])[:5]) if snip]
    context = "\n\n".join(f"{snip['path']} (around line {snip['line']}):\n{snip['code']}"
                          for snip in snippets)
    prompt = _FIX_PROMPT.format(
        max_files=cfg.EVOLUTION_MAX_FILES, max_kb=_MAX_FILE_KB
    ) + (f"\nProject files: {_context(project)}\n\nFailing output:\n{failure_text[-2500:]}"
         f"\n\nCode context:\n{context[:3000]}")
    reply = str(chat(prompt, json_mode=True, max_tokens=1600) or "")
    data = extract_json(reply)
    if not isinstance(data, dict):
        raise ValueError("The model did not return usable edits.")
    edits = _validate_edits(project, data.get("edits"))
    return edits, str(data.get("diagnosis") or "")[:400]


def _write(project: Path, edits: list[dict]) -> None:
    for edit in edits:
        target = project / edit["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(edit["content"], encoding="utf-8")


def _restore(project: Path, edits: list[dict]) -> None:
    for edit in edits:
        target = project / edit["path"]
        if not edit.get("existed"):
            if target.exists():
                target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(edit.get("original") or "", encoding="utf-8")


def _models(chat: Optional[Chat]) -> Optional[Chat]:
    if chat is not None:
        return chat
    try:
        if brain.status().get("online"):
            return brain.chat
    except Exception as exc:  # a dead provider chain must not hang the engine
        log.warning("brain status unavailable: %s", exc)
    return None


def repair(project: str = ".", confirm: bool = False,
           max_rounds: Optional[int] = None, chat: Optional[Chat] = None,
           tester: Optional[Tester] = None, runner: str = "auto") -> dict:
    """Diagnose and try to fix a project, rolling back anything unverified."""
    if not cfg.DEBUG_ENABLED:
        raise PermissionError("The debugging engine is disabled (DEBUG_ENABLED=false).")
    if not confirm:
        raise PermissionError("Repairing a project needs explicit confirmation.")
    root = _project(project)
    own = Path(cfg.ROOT).resolve()
    if root == own or own in root.parents:
        raise PermissionError(
            "The debugging engine refuses JARVIS's own source; use the "
            "evolution proposals flow.")
    rounds = max(0, min(int(max_rounds if max_rounds is not None
                            else cfg.DEBUG_MAX_FIX_ROUNDS), 4))
    run_id = _add_run(str(root), "repair")

    result = _run_tests(root, tester, runner)
    parsed = parse_output(str(result.get("output") or ""),
                          fallback_ok=bool(result.get("ok")))
    before = parsed
    if parsed["ok"]:
        _update_run(run_id, status="already_passing",
                    summary=json.dumps(_summary(parsed)))
        return {"ok": True, "status": "already_passing", "rounds": 0,
                "before": parsed, "after": parsed, "files": [], "run_id": run_id}

    model = _models(chat)
    if model is None or rounds == 0:
        status = "needs_model" if model is None else "diagnosed"
        message = ("No model is online; run diagnose only." if model is None
                   else "Fix rounds are disabled; run diagnose only.")
        _update_run(run_id, status=status, summary=json.dumps(_summary(parsed)),
                    report=json.dumps(parsed)[:60000])
        security.audit("debug_repair", "high", status=status, target=str(root),
                       detail=_summary(parsed))
        return {"ok": False, "status": status, "rounds": 0, "before": parsed,
                "after": parsed, "files": [], "error": message, "run_id": run_id}

    archive: Optional[Path] = None
    try:
        archive = devtools.backup_archive(str(root), f"debug-{run_id}")
    except Exception as exc:
        log.warning("debug backup failed: %s", exc)

    tracked: dict[str, dict] = {}
    diagnosis = ""
    status = "failed"
    try:
        for _round in range(1, rounds + 1):
            if security.halted():
                status = "cancelled"
                break
            edits, diagnosis = _ask_edits(parsed, root, model)
            for edit in edits:
                tracked.setdefault(edit["path"], edit)
            _write(root, edits)
            result = _run_tests(root, tester, runner)
            parsed = parse_output(str(result.get("output") or ""),
                                  fallback_ok=bool(result.get("ok")))
            if parsed["ok"]:
                status = "fixed"
                break
        if status != "fixed":
            _restore(root, list(tracked.values()))
    except Exception as exc:
        log.warning("debug repair failed: %s", exc)
        _restore(root, list(tracked.values()))
        status = "failed"
        diagnosis = f"Repair error: {exc}"
    report = {
        "status": status,
        "diagnosis": diagnosis,
        "rounds": rounds,
        "files": sorted(tracked),
        "backup": str(archive) if archive else None,
        "result": parsed,
    }
    _update_run(run_id, status=status, summary=json.dumps(_summary(parsed)),
                report=json.dumps(report)[:60000])
    security.audit("debug_repair", "high",
                   status="ok" if status == "fixed" else status,
                   target=str(root),
                   detail={"files": report["files"], "project": str(root)})
    return {"ok": status == "fixed", "status": status, "rounds": rounds,
            "before": before, "after": parsed,
            "files": report["files"], "backup": report["backup"],
            "diagnosis": diagnosis, "run_id": run_id}
