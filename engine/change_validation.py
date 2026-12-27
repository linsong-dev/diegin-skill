# -*- coding: utf-8 -*-
"""Episode-scoped minimum validation for code, hook, and config changes.

PostToolUse only marks an Episode as changed. Stop finalizes that Episode once:
it hashes the final runtime code/hook/config state, runs the existing self-check,
and appends an immutable validation record. A failed check blocks delivery.

The source copy is deployed through sync.ps1. Hook payloads pass command hashes
instead of raw commands and may use a UTF-8 payload file so PowerShell -> Python
transfer cannot fail on a lone surrogate or partial escape sequence.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional


SCHEMA_PENDING = "dgen-change-validation-pending/v1"
SCHEMA_RECORD = "dgen-episode-validation/v1"
CHECK_COMMAND = "python engine/diegin_self_check.py"
VALIDATION_FAILURE_PREFIX = "代码变更验证失败"

_CODE_SUFFIXES = {
    ".py", ".ps1", ".json", ".toml", ".yaml", ".yml",
    ".cmd", ".bat", ".sh", ".js", ".mjs", ".ts", ".md",
}
_IGNORED_PARTS = {
    "__pycache__", ".git", "bin", "var", "workspace",
}
_IGNORED_FILE_RE = re.compile(
    r"(?:\.pre_|\.bak|\.tmp|\.pyc$|\.log$|\.lock$|~$)", re.IGNORECASE
)
_SHALOU_RE = re.compile(
    r"沙漏|shalou|检索|召回|记忆库|memory\.db|retriev|recall",
    re.IGNORECASE,
)


class ChangeValidationError(RuntimeError):
    """Raised when validation state cannot be trusted."""


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat()


def _default_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _state_dir(root: Path, state_dir: Optional[os.PathLike[str] | str]) -> Path:
    return Path(state_dir) if state_dir else root / "var" / "state"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(str(text).encode("utf-8", errors="replace"))


def _read_json(path: Path, default: Any, *, strict: bool = False) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except Exception as exc:
        if strict:
            raise ChangeValidationError(f"invalid_json:{path.name}:{exc}") from exc
        return default


def _write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp_{os.getpid()}_{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


@contextlib.contextmanager
def _exclusive_lock(path: Path, timeout: float = 120.0):
    """Cross-process lock for validation state and task annotation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    deadline = time.monotonic() + timeout
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"lock_timeout:{path.name}")
                    time.sleep(0.05)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"lock_timeout:{path.name}")
                    time.sleep(0.05)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def _load_current_intent(state: Path) -> Dict[str, Any]:
    value = _read_json(state / "current_intent.json", {}, strict=False)
    return value if isinstance(value, dict) else {}


def _bind_task_from_session(
    state: Path,
    session_id: str,
    *,
    include_completed: bool = False,
) -> str:
    """Resolve the live task owned by one stable provider thread."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    sessions = _read_json(state / "constancy_sessions.json", {}, strict=False)
    by_session = sessions.get("sessions") if isinstance(sessions, dict) else {}
    record = by_session.get(sid) if isinstance(by_session, dict) else {}
    task_ids = record.get("task_ids") if isinstance(record, dict) else []
    tasks = _read_json(state / "constancy_tasks.json", {}, strict=False)
    if not isinstance(task_ids, list) or not isinstance(tasks, dict):
        return ""
    allowed = {"paused", "blocked", "active"}
    if include_completed:
        allowed.add("completed")
    for task_id in reversed(task_ids):
        task = tasks.get(str(task_id))
        if isinstance(task, dict) and str(task.get("status") or "") in allowed:
            return str(task_id)
    return ""


def _episode_binding_kind(episode: Dict[str, Any], fallback_turn_id: str = "") -> str:
    """Return task/session-turn/missing without inventing a fake Constancy task."""
    task_id = str(episode.get("task_id") or "").strip()
    if task_id:
        return "task"
    session_id = str(episode.get("session_id") or "").strip()
    turn_id = str(episode.get("turn_id") or fallback_turn_id or "").strip()
    if session_id and turn_id:
        return "session_turn"
    return "missing"


def _normalise_path(raw: str, root: Path) -> str:
    text = str(raw or "").strip().strip("\"'")
    if not text:
        return ""
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=False)
        return resolved.relative_to(root.resolve()).as_posix()
    except Exception:
        return str(text).replace("\\", "/")


def extract_changed_paths(
    payload: Dict[str, Any], root: Optional[Path] = None
) -> list[str]:
    """Extract bounded path evidence from common edit payload shapes."""
    root = Path(root or _default_root())
    tool_input = payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    raw_paths: list[str] = []

    for key in ("path", "file_path", "target_path"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            raw_paths.append(value)

    patch = tool_input.get("patch")
    if not isinstance(patch, str):
        patch = payload.get("patch")
    if not isinstance(patch, str):
        patch = payload.get("command")
    if isinstance(patch, str):
        for match in re.finditer(
            r"^\*\*\*\s+(?:Update|Add|Delete) File:\s*(.+?)\s*$",
            patch,
            flags=re.MULTILINE,
        ):
            raw_paths.append(match.group(1))

    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        normalised = _normalise_path(raw, root)
        if normalised and normalised not in seen:
            seen.add(normalised)
            result.append(normalised)
        if len(result) >= 50:
            break
    return result


def _episode_key(task_id: str, session_id: str, turn_id: str) -> str:
    if task_id:
        return task_id
    if session_id:
        return f"{session_id}:{turn_id or 'unknown'}"
    raise ChangeValidationError("episode_identity_missing")


def _payload_prompt(payload: Dict[str, Any], intent: Dict[str, Any]) -> str:
    return "\n".join(
        str(payload.get(key) or "")
        for key in ("prompt", "intent_summary")
    ) + "\n" + str(intent.get("prompt") or intent.get("intent_summary") or "")


def mark_change(
    payload: Dict[str, Any],
    *,
    root: Optional[os.PathLike[str] | str] = None,
    state_dir: Optional[os.PathLike[str] | str] = None,
) -> Dict[str, Any]:
    """Merge one PostToolUse change into the current Episode pending record."""
    root_path = Path(root or _default_root()).resolve()
    state = _state_dir(root_path, state_dir)
    intent = _load_current_intent(state)
    session_id = str(
        payload.get("session_id")
        or os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("CODEX_SESSION_ID")
        or ""
    ).strip()
    task_id = str(payload.get("task_id") or "").strip()
    intent_task = str(intent.get("task_id") or "").strip()
    intent_session = str(intent.get("session_id") or "").strip()
    intent_turn = str(intent.get("turn_id") or "").strip()
    turn_id = str(
        payload.get("turn_id")
        or (intent_turn if intent_session == session_id else "")
    ).strip()
    intent_matches_episode = bool(
        session_id
        and turn_id
        and intent_session == session_id
        and intent_turn == turn_id
    )
    if not task_id:
        if intent_matches_episode and intent_task:
            task_id = intent_task
        elif not (intent_matches_episode and not intent_task):
            task_id = _bind_task_from_session(state, session_id)
    intent_task_matches = bool(intent_task and task_id and intent_task == task_id)
    exact_ephemeral_turn = bool(
        intent_matches_episode and not intent_task and not task_id
    )
    if not (intent_task_matches or exact_ephemeral_turn):
        intent = {}
    key = _episode_key(task_id, session_id, turn_id)
    tool_name = str(payload.get("tool_name") or "unknown")[:80]
    command = str(payload.get("command") or "")
    command_hash = str(payload.get("command_hash") or "").strip().lower()
    if not command_hash and command:
        command_hash = _sha256_text(command)[:16]
    changed_paths = payload.get("changed_paths")
    if not isinstance(changed_paths, list):
        changed_paths = extract_changed_paths(payload, root_path)
    changed_paths = [str(item)[:500] for item in changed_paths[:50] if str(item).strip()]
    source_health_required = bool(_SHALOU_RE.search(_payload_prompt(payload, intent))) or any(
        "shalou" in item.lower() or "沙漏" in item for item in changed_paths
    )

    pending_path = state / "dgen_validation_pending.json"
    with _exclusive_lock(state / ".dgen_validation_pending.lock"):
        pending = _read_json(
            pending_path,
            {"schema": SCHEMA_PENDING, "revision": 0, "episodes": {}},
            strict=True,
        )
        if not isinstance(pending, dict):
            raise ChangeValidationError("pending_schema_invalid")
        episodes = pending.get("episodes")
        if not isinstance(episodes, dict):
            episodes = {}
        now = _now_iso()
        record = episodes.get(key)
        if not isinstance(record, dict):
            record = {
                "episode_id": key,
                "task_id": task_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "first_marked_at": now,
                "change_count": 0,
                "changed_tools": [],
                "changed_paths": [],
                "command_hashes": [],
            }
        record.update({
            "task_id": task_id or record.get("task_id", ""),
            "session_id": session_id or record.get("session_id", ""),
            "turn_id": turn_id or record.get("turn_id", ""),
            "last_marked_at": now,
            "change_count": int(record.get("change_count", 0) or 0) + 1,
            "source_health_required": bool(
                record.get("source_health_required") or source_health_required
            ),
        })
        if tool_name and tool_name not in record["changed_tools"]:
            record["changed_tools"] = (record.get("changed_tools") or [])[-19:] + [tool_name]
        existing_paths = set(record.get("changed_paths") or [])
        for item in changed_paths:
            if item not in existing_paths and len(record["changed_paths"]) < 50:
                record["changed_paths"].append(item)
                existing_paths.add(item)
        if command_hash:
            hashes = record.get("command_hashes") or []
            if command_hash not in hashes:
                record["command_hashes"] = (hashes + [command_hash])[-20:]
        revision = int(pending.get("revision", 0) or 0) + 1
        pending["schema"] = SCHEMA_PENDING
        pending["revision"] = revision
        record["pending_revision"] = revision
        episodes[key] = record
        pending["episodes"] = episodes
        _write_json_atomic(pending_path, pending)
        # A successful mark supersedes any earlier wire-transfer error.
        wire_error = state / "dgen_validation_wire_error.json"
        if wire_error.exists():
            try:
                wire_error.unlink()
            except OSError:
                pass

    # A new edit invalidates prior acceptance evidence for the same task.
    tasks_path = state / "constancy_tasks.json"
    if task_id and tasks_path.exists():
        try:
            with _exclusive_lock(
                tasks_path.parent / ".constancy_tasks.validation.lock"
            ):
                tasks = _read_json(tasks_path, {}, strict=True)
                task = tasks.get(task_id) if isinstance(tasks, dict) else None
                if isinstance(task, dict):
                    last_validation = task.get("last_validation")
                    if isinstance(last_validation, dict):
                        last_validation["status"] = "superseded"
                        last_validation["superseded_at"] = now
                    context = task.get("context")
                    context = context if isinstance(context, dict) else {}
                    context["validation_dirty_at"] = now
                    context["last_validation_status"] = "superseded"
                    task["context"] = context
                    task["updated_at"] = now
                    _write_json_atomic(tasks_path, tasks)
        except ChangeValidationError:
            raise
        except Exception:
            pass

    return {
        "status": "marked",
        "episode_id": key,
        "task_id": record.get("task_id", ""),
        "session_id": record.get("session_id", ""),
        "change_count": record.get("change_count", 0),
    }


def _iter_state_files(root: Path) -> Iterable[Path]:
    for rel_dir in ("engine", "hooks", "config"):
        base = root / rel_dir
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            if any(part in _IGNORED_PARTS for part in relative.parts):
                continue
            if _IGNORED_FILE_RE.search(path.name):
                continue
            if path.suffix.lower() not in _CODE_SUFFIXES:
                continue
            yield path
    for name in (".codex-plugin/plugin.json", "AGENTS.md", "SKILL.md"):
        path = root / name
        if path.is_file():
            yield path


def compute_change_state(root: Path) -> Dict[str, Any]:
    """Hash the final code/hook/config state, independent of timestamps."""
    entries: list[tuple[str, str, str]] = []
    for path in _iter_state_files(root):
        relative = path.relative_to(root).as_posix()
        group = relative.split("/", 1)[0] if "/" in relative else "root"
        entries.append((relative, group, _sha256_bytes(path.read_bytes())))
    entries.sort()
    manifest = "\n".join(f"{rel}\0{group}\0{digest}" for rel, group, digest in entries)
    groups: Dict[str, list[str]] = {}
    for relative, group, digest in entries:
        groups.setdefault(group, []).append(f"{relative}\0{digest}")
    group_hashes = {
        group: _sha256_text("\n".join(sorted(lines)))
        for group, lines in sorted(groups.items())
    }
    return {
        "state_hash": _sha256_text(manifest),
        "file_count": len(entries),
        "groups": group_hashes,
    }


def _parse_json_output(text: str) -> Optional[Dict[str, Any]]:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except Exception:
        pass
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
            if isinstance(value, dict):
                return value
        except Exception:
            continue
    return None


def run_self_check(root: Path) -> Dict[str, Any]:
    process = subprocess.run(
        [sys.executable, "engine/diegin_self_check.py"],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    payload = _parse_json_output(process.stdout) or {}
    failed_checks = payload.get("failed_checks")
    failed_checks = failed_checks if isinstance(failed_checks, list) else []
    status = str(payload.get("status") or "unknown")
    passed = (
        process.returncode == 0
        and status == "ok"
        and isinstance(payload.get("failed_checks"), list)
        and not failed_checks
    )
    reason = ""
    if not passed:
        detail = failed_checks or process.stderr.strip() or process.stdout.strip()
        reason = (
            f"self_check exit={process.returncode}, status={status}, "
            f"failed_checks={json.dumps(failed_checks, ensure_ascii=False)}"
        )
        if not failed_checks and detail:
            reason += f", detail={str(detail)[:300]}"
    return {
        "passed": passed,
        "command": CHECK_COMMAND,
        "exit_code": process.returncode,
        "status": status,
        "failed_checks": failed_checks,
        "reason": reason,
    }


def _run_source_probe() -> Dict[str, Any]:
    try:
        from evo import source_health

        result = source_health.probe("shalou")
        if not isinstance(result, dict):
            raise ChangeValidationError("source_probe_invalid_result")
        state = result.get("state") if isinstance(result.get("state"), dict) else {}
        return {
            "required": True,
            "ok": bool(result.get("ok")),
            "source": "shalou",
            "loaded": bool(result.get("loaded")),
            "mode": str(state.get("mode") or ""),
            "rule_count": result.get("rule_count"),
            "reason": "" if result.get("ok") else str(result)[:300],
        }
    except Exception as exc:
        return {
            "required": True,
            "ok": False,
            "source": "shalou",
            "loaded": False,
            "mode": "",
            "rule_count": None,
            "reason": str(exc)[:300],
        }


def _update_task_validation(
    tasks_path: Path,
    task_id: str,
    record: Dict[str, Any],
) -> str:
    if not task_id:
        return "missing_task_id"
    if not tasks_path.exists():
        return "missing_task_file"
    with _exclusive_lock(tasks_path.parent / ".constancy_tasks.validation.lock"):
        tasks = _read_json(tasks_path, {}, strict=True)
        if not isinstance(tasks, dict) or not isinstance(tasks.get(task_id), dict):
            return "missing_task"
        task = tasks[task_id]
        validation = record["final_state"]
        task["last_validation"] = {
            "validation_id": record["validation_id"],
            "status": validation["status"],
            "state_hash": validation["state_hash"],
            "ts": record["recorded_at"],
        }
        history = task.get("validation_history")
        history = history if isinstance(history, list) else []
        history.append(record["validation_id"])
        task["validation_history"] = history[-20:]
        context = task.get("context")
        context = context if isinstance(context, dict) else {}
        context.update({
            "last_validation_id": record["validation_id"],
            "last_validation_status": validation["status"],
            "last_validation_state_hash": validation["state_hash"],
        })
        task["context"] = context
        if validation["status"] == "failed":
            if str(task.get("status") or "") not in ("completed", "abandoned"):
                task["status"] = "blocked"
            task["blocker_report"] = (
                f"{VALIDATION_FAILURE_PREFIX}: {record['failure_reason']}"
            )[:2000]
        elif str(task.get("blocker_report") or "").startswith(VALIDATION_FAILURE_PREFIX):
            task["blocker_report"] = ""
            if str(task.get("status") or "") == "blocked":
                task["status"] = "paused"
        task["updated_at"] = _now_iso()
        _write_json_atomic(tasks_path, tasks)
    return "updated"


def _select_pending(
    pending: Dict[str, Any],
    *,
    session_id: str,
    turn_id: str,
    task_id: str,
) -> tuple[Optional[str], Optional[Dict[str, Any]]]:
    episodes = pending.get("episodes")
    if not isinstance(episodes, dict):
        return None, None
    matches: list[tuple[str, Dict[str, Any]]] = []
    for key, value in episodes.items():
        if not isinstance(value, dict):
            continue
        if session_id and str(value.get("session_id") or "") != session_id:
            continue
        if task_id and str(value.get("task_id") or "") != task_id:
            continue
        if turn_id and str(value.get("turn_id") or "") not in ("", turn_id):
            continue
        matches.append((str(key), value))
    if not matches:
        return None, None
    matches.sort(key=lambda item: str(item[1].get("last_marked_at") or ""), reverse=True)
    return matches[0]


def finalize_pending(
    *,
    root: Optional[os.PathLike[str] | str] = None,
    state_dir: Optional[os.PathLike[str] | str] = None,
    session_id: str = "",
    turn_id: str = "",
    task_id: str = "",
    check_runner: Optional[Callable[[Path], Dict[str, Any]]] = None,
    source_probe: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Validate the final changed state once and append one Episode record."""
    root_path = Path(root or _default_root()).resolve()
    state = _state_dir(root_path, state_dir)
    pending_path = state / "dgen_validation_pending.json"
    if not pending_path.exists():
        return {"status": "none", "reason": "no_pending_episode"}

    with _exclusive_lock(state / ".dgen_validation_pending.lock"):
        pending = _read_json(pending_path, {}, strict=True)
        intent = _load_current_intent(state)
        # The pending Episode owns its task identity. current_intent is only
        # trusted when its session and turn both identify this exact Stop.
        bound_task = str(task_id or "").strip()
        intent_task = str(intent.get("task_id") or "").strip()
        intent_session = str(intent.get("session_id") or "").strip()
        intent_turn = str(intent.get("turn_id") or "").strip()
        intent_matches_episode = bool(
            session_id
            and turn_id
            and intent_session == str(session_id or "").strip()
            and intent_turn == str(turn_id or "").strip()
        )
        if (
            not bound_task
            and intent_task
            and intent_matches_episode
        ):
            bound_task = intent_task
        if not bound_task and not (
            intent_matches_episode and not intent_task
        ):
            bound_task = _bind_task_from_session(
                state,
                session_id,
                include_completed=True,
            )
        key, episode = _select_pending(
            pending,
            session_id=str(session_id or ""),
            turn_id=str(turn_id or ""),
            task_id=bound_task,
        )
        if key is None:
            key, episode = _select_pending(
                pending,
                session_id=str(session_id or ""),
                turn_id=str(turn_id or ""),
                task_id="",
            )
            if (
                key is not None
                and isinstance(episode, dict)
                and not str(episode.get("task_id") or "").strip()
                and bound_task
            ):
                episode["task_id"] = bound_task
        # PostToolUse may have seen a stale provider thread and left an unbound
        # episode while an earlier change remains bound to the same task.
        if key is None and bound_task:
            key, episode = _select_pending(
                pending,
                session_id="",
                turn_id="",
                task_id=bound_task,
            )
        if key is None or episode is None:
            return {"status": "none", "reason": "no_matching_pending_episode"}

        before_state = compute_change_state(root_path)
        check = (check_runner or run_self_check)(root_path)
        if not isinstance(check, dict):
            check = {
                "passed": False,
                "command": CHECK_COMMAND,
                "exit_code": None,
                "status": "error",
                "failed_checks": [],
                "reason": "check_runner_invalid_result",
            }
        after_state = compute_change_state(root_path)

        failure_parts: list[str] = []
        binding_kind = _episode_binding_kind(episode, fallback_turn_id=turn_id)
        if binding_kind == "missing":
            failure_parts.append("episode_identity_missing")
        if before_state["state_hash"] != after_state["state_hash"]:
            failure_parts.append("state_changed_during_validation")
        if not check.get("passed"):
            failure_parts.append(str(check.get("reason") or "self_check_failed"))

        health = None
        if bool(episode.get("source_health_required")):
            health = (source_probe or _run_source_probe)()
            if not isinstance(health, dict):
                health = {
                    "required": True,
                    "ok": False,
                    "source": "shalou",
                    "reason": "source_probe_invalid_result",
                }
            if not health.get("ok"):
                failure_parts.append(
                    "source_health_failed: " + str(health.get("reason") or "not_ok")
                )

        final_status = "failed" if failure_parts else "passed"
        failure_reason = "; ".join(failure_parts)
        validation_id = (
            "val_"
            + datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            + "_"
            + after_state["state_hash"][:12]
        )
        record = {
            "schema": SCHEMA_RECORD,
            "validation_id": validation_id,
            "episode_id": key,
            "task_id": str(episode.get("task_id") or ""),
            "binding_kind": binding_kind,
            "session_id": str(episode.get("session_id") or ""),
            "turn_id": str(episode.get("turn_id") or ""),
            "change_count": int(episode.get("change_count", 0) or 0),
            "changed_tools": episode.get("changed_tools") or [],
            "changed_paths": episode.get("changed_paths") or [],
            "command_hashes": episode.get("command_hashes") or [],
            "first_marked_at": episode.get("first_marked_at", ""),
            "last_marked_at": episode.get("last_marked_at", ""),
            "recorded_at": _now_iso(),
            "change_state": {
                "state_hash_before": before_state["state_hash"],
                "file_count": after_state["file_count"],
                "groups": after_state["groups"],
            },
            "check": {
                "command": str(check.get("command") or CHECK_COMMAND),
                "exit_code": check.get("exit_code"),
                "status": str(check.get("status") or "unknown"),
                "failed_checks": check.get("failed_checks") or [],
            },
            "source_health_probe": health,
            "final_state": {
                "status": final_status,
                "delivery": "normal" if final_status == "passed" else "blocked",
                "state_hash": after_state["state_hash"],
            },
            "failure_reason": failure_reason,
        }

        record_path = state / "dgen_episode_validation_log.json"
        log = _read_json(
            record_path,
            {"schema": SCHEMA_RECORD, "records": []},
            strict=True,
        )
        if not isinstance(log, dict):
            raise ChangeValidationError("validation_log_schema_invalid")
        records = log.get("records")
        records = records if isinstance(records, list) else []
        records.append(record)
        # sync.ps1 may replace code, but validation evidence remains append-only.
        log = {
            "schema": SCHEMA_RECORD,
            "records": records,
        }
        _write_json_atomic(record_path, log)

        task_update = _update_task_validation(
            state / "constancy_tasks.json",
            str(episode.get("task_id") or ""),
            record,
        )
        episodes = pending.get("episodes")
        if isinstance(episodes, dict):
            episodes.pop(key, None)
            pending["episodes"] = episodes
            _write_json_atomic(pending_path, pending)

    return {
        "status": final_status,
        "validation_id": validation_id,
        "episode_id": key,
        "task_id": record["task_id"],
        "binding_kind": binding_kind,
        "state_hash": record["final_state"]["state_hash"],
        "delivery": record["final_state"]["delivery"],
        "failure_reason": failure_reason,
        "task_update": task_update,
    }


def _read_stdin_json(payload_file: str = "") -> Dict[str, Any]:
    if payload_file:
        raw = Path(payload_file).read_text(encoding="utf-8-sig").strip()
    else:
        raw = sys.stdin.read().strip()
    if not raw:
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ChangeValidationError("stdin_payload_must_be_object")
    return value


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    mark = sub.add_parser("mark")
    mark.add_argument("--root", default="")
    mark.add_argument("--state-dir", default="")
    mark.add_argument("--payload-file", default="")

    finalize = sub.add_parser("finalize")
    finalize.add_argument("--root", default="")
    finalize.add_argument("--state-dir", default="")
    finalize.add_argument("--session-id", default="")
    finalize.add_argument("--turn-id", default="")
    finalize.add_argument("--task-id", default="")

    args = parser.parse_args(argv)
    try:
        if args.command == "mark":
            result = mark_change(
                _read_stdin_json(args.payload_file),
                root=args.root or None,
                state_dir=args.state_dir or None,
            )
        else:
            result = finalize_pending(
                root=args.root or None,
                state_dir=args.state_dir or None,
                session_id=args.session_id,
                turn_id=args.turn_id,
                task_id=args.task_id,
            )
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0
    except Exception as exc:
        print(json.dumps({
            "status": "error",
            "reason": str(exc)[:500],
            "delivery": "blocked",
        }, ensure_ascii=False, separators=(",", ":")))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
