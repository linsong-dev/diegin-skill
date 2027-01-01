# -*- coding: utf-8 -*-
"""迭进 · engine_state 权威状态契约（P1.1）。

真源是 Shalou 数据库 ``engine_state`` 空间中的单文档单元
``uid=engine_state_doc``。本模块只提供受控读写：

* 读：先读权威文档；仅在文档或字段缺失时回落 legacy 载体。
* 写：在同一 SQLite 写事务内读取、深拷贝更新、Schema 校验并提交。
* 失败：非法候选在写库前拒绝；任何写入异常回滚，不改权威值。

legacy 文件只是兼容读层，永远不会由本模块写入。
"""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import time
from pathlib import Path


_HERE = Path(__file__).resolve().parent
_DG = _HERE.parent.parent
_CODEX_FALLBACK = _DG.parent
_STATE_FALLBACK = _DG / "var" / "state"

DOC_UID = "engine_state_doc"
SPACE = "engine_state"

# JSON Pointer 前缀 → legacy 文件与字段名（仅读）。匹配时取最长前缀。
_LEGACY = (
    ("/runtime", "phase_state.json", "runtime"),
    ("/runtime/current_round_id", "self_mirror.json", "round"),
    ("/mode", "holder_state.json", "modes"),
    ("/mode/attack7", "dgen_enforcement_mode.json", "mode"),
    ("/pose", "__shalou_flip_state__", "pose"),
    ("/signals/governor_queue", "ch10_signals.json", "signals"),
    ("/resource", "detect_health.json", "resource"),
    ("/persistence", "source_health.json", "persistence"),
    ("/pending/pending_queue", "pending_queue.json", "items"),
    ("/pending/tool_exit_queue", "detect_pending.json", "pending"),
    ("/baseline", "system_baseline.json", "baseline"),
    ("/zombie_recovery", "dgen_circuit_breaker.json", "zombie_recovery"),
    ("/last_decision_summary", "dgen_status.txt", "last_decision_summary"),
)


class EngineStatePointerError(ValueError):
    """Raised when a JSON Pointer is malformed or cannot be updated."""


def _issue(path, code, message):
    return {"path": path, "code": code, "message": message}


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _walk_parts(document, parts):
    current = document
    for token in parts:
        if isinstance(current, dict):
            if token not in current:
                return False, None
            current = current[token]
        elif isinstance(current, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
                return False, None
            index = int(token)
            if index >= len(current):
                return False, None
            current = current[index]
        else:
            return False, None
    return True, current


def _check_bool(document, path, parts, issues):
    found, value = _walk_parts(document, parts)
    if found and not isinstance(value, bool):
        issues.append(_issue(path, "%s_type" % parts[-1], "must be boolean"))


def _check_nonnegative_int(document, path, parts, issues):
    found, value = _walk_parts(document, parts)
    if not found:
        return
    field = parts[-1]
    if not _is_int(value):
        issues.append(_issue(path, "%s_type" % field, "must be an integer"))
    elif value < 0:
        issues.append(_issue(path, "%s_range" % field, "must be >= 0"))


def validate_engine_state(document):
    """Validate known fields without materialising absent optional values.

    Unknown fields remain allowed so additive migrations are not blocked by
    an older reader. Missing optional fields are not interpreted as false.
    """
    issues = []
    if not isinstance(document, dict):
        issues.append(_issue("$", "root_type", "document must be a JSON object"))
        return {"valid": False, "issues": issues}

    runtime = document.get("runtime")
    if runtime is not None and not isinstance(runtime, dict):
        issues.append(_issue("/runtime", "runtime_type", "runtime must be an object"))
    elif isinstance(runtime, dict):
        for key in ("cold_start", "autonomous_mode"):
            _check_bool(document, "/runtime/%s" % key, ("runtime", key), issues)

        for key in ("offline_rounds", "nested_depth", "checkpoint_count"):
            _check_nonnegative_int(
                document, "/runtime/%s" % key, ("runtime", key), issues
            )

        if "cold_start_end_round" in runtime:
            value = runtime["cold_start_end_round"]
            if value is not None and (not _is_int(value) or value < 0):
                issues.append(
                    _issue(
                        "/runtime/cold_start_end_round",
                        "cold_start_end_round_type",
                        "must be null or a non-negative integer",
                    )
                )

        if "current_round_id" in runtime:
            value = runtime["current_round_id"]
            if not isinstance(value, str) or not value.strip():
                issues.append(
                    _issue(
                        "/runtime/current_round_id",
                        "current_round_id_type",
                        "must be a non-empty string",
                    )
                )

        if "current_task_id" in runtime:
            value = runtime["current_task_id"]
            if value is not None and not isinstance(value, str):
                issues.append(
                    _issue(
                        "/runtime/current_task_id",
                        "current_task_id_type",
                        "must be null or a string",
                    )
                )

        depth_by_tree = runtime.get("nested_depth_by_tree")
        if depth_by_tree is not None:
            if not isinstance(depth_by_tree, dict):
                issues.append(
                    _issue(
                        "/runtime/nested_depth_by_tree",
                        "nested_depth_by_tree_type",
                        "must be an object",
                    )
                )
            else:
                for tree_id, depth in depth_by_tree.items():
                    if (
                        not isinstance(tree_id, str)
                        or not _is_int(depth)
                        or depth < 0
                    ):
                        issues.append(
                            _issue(
                                "/runtime/nested_depth_by_tree/%s" % tree_id,
                                "nested_depth_by_tree_entry_type",
                                "keys must be strings and values non-negative integers",
                            )
                        )

    pose = document.get("pose")
    if pose is not None and not isinstance(pose, dict):
        issues.append(_issue("/pose", "pose_type", "pose must be an object"))
    elif isinstance(pose, dict):
        if "last_flip_round" in pose:
            value = pose["last_flip_round"]
            if value is not None and (not _is_int(value) or value < 0):
                issues.append(
                    _issue(
                        "/pose/last_flip_round",
                        "last_flip_round_type",
                        "must be null or a non-negative integer",
                    )
                )
        _check_nonnegative_int(
            document,
            "/pose/flip_cooldown",
            ("pose", "flip_cooldown"),
            issues,
        )
        if "observed" in pose and not isinstance(pose["observed"], dict):
            issues.append(
                _issue(
                    "/pose/observed",
                    "pose_observed_type",
                    "observed must be an object",
                )
            )

    mode = document.get("mode")
    if mode is not None and not isinstance(mode, dict):
        issues.append(_issue("/mode", "mode_type", "mode must be an object"))
    elif isinstance(mode, dict):
        for lock_name in ("silent_lockout", "conservative_running"):
            lock = mode.get(lock_name)
            lock_path = "/mode/%s" % lock_name
            if lock is not None and not isinstance(lock, dict):
                issues.append(
                    _issue(lock_path, "%s_type" % lock_name, "must be an object")
                )
                continue
            if isinstance(lock, dict) and "active" in lock:
                if not isinstance(lock["active"], bool):
                    issues.append(
                        _issue(
                            lock_path + "/active",
                            "%s_active_type" % lock_name,
                            "active must be boolean",
                        )
                    )
            if isinstance(lock, dict):
                for key in ("checkpoints_elapsed", "diagnosis_passed_count"):
                    if key in lock:
                        _check_nonnegative_int(
                            document,
                            "%s/%s" % (lock_path, key),
                            ("mode", lock_name, key),
                            issues,
                        )

        silent = mode.get("silent_lockout")
        conservative = mode.get("conservative_running")
        silent_active = isinstance(silent, dict) and silent.get("active") is True
        conservative_active = (
            isinstance(conservative, dict)
            and conservative.get("active") is True
        )
        if silent_active and conservative_active:
            issues.append(
                _issue(
                    "/mode",
                    "lock_state_conflict",
                    "silent_lockout and conservative_running cannot both be active",
                )
            )

        if "audit_readonly" in mode and not isinstance(mode["audit_readonly"], bool):
            issues.append(
                _issue(
                    "/mode/audit_readonly",
                    "audit_readonly_type",
                    "audit_readonly must be boolean",
                )
            )

    persistence = document.get("persistence")
    if persistence is not None and not isinstance(persistence, dict):
        issues.append(
            _issue(
                "/persistence",
                "persistence_type",
                "persistence must be an object",
            )
        )
    elif isinstance(persistence, dict):
        _check_nonnegative_int(
            document,
            "/persistence/local_wal_size",
            ("persistence", "local_wal_size"),
            issues,
        )
        replay_dedup = persistence.get("replay_dedup")
        if replay_dedup is not None:
            if not isinstance(replay_dedup, dict):
                issues.append(
                    _issue(
                        "/persistence/replay_dedup",
                        "replay_dedup_type",
                        "replay_dedup must be an object keyed by replay key",
                    )
                )
            elif len(replay_dedup) > 500:
                issues.append(
                    _issue(
                        "/persistence/replay_dedup",
                        "replay_dedup_capacity",
                        "replay_dedup must retain at most 500 entries",
                    )
                )
            else:
                for replay_key, entry in replay_dedup.items():
                    if not isinstance(replay_key, str) or not replay_key.strip():
                        issues.append(
                            _issue(
                                "/persistence/replay_dedup",
                                "replay_dedup_key_type",
                                "replay keys must be non-empty strings",
                            )
                        )
                    elif not isinstance(entry, dict):
                        issues.append(
                            _issue(
                                "/persistence/replay_dedup/%s" % replay_key,
                                "replay_dedup_entry_type",
                                "each replay entry must be an object",
                            )
                        )

    zombie = document.get("zombie_recovery")
    if zombie is not None and not isinstance(zombie, dict):
        issues.append(
            _issue(
                "/zombie_recovery",
                "zombie_recovery_type",
                "zombie_recovery must be an object",
            )
        )
    elif isinstance(zombie, dict) and "checkpoints_elapsed" in zombie:
        _check_nonnegative_int(
            document,
            "/zombie_recovery/checkpoints_elapsed",
            ("zombie_recovery", "checkpoints_elapsed"),
            issues,
        )

    try:
        json.dumps(document, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        issues.append(_issue("$", "not_json_serializable", str(exc)[:200]))

    return {"valid": not issues, "issues": issues}


def _decode_pointer_token(token):
    output = []
    index = 0
    while index < len(token):
        char = token[index]
        if char != "~":
            output.append(char)
            index += 1
            continue
        if index + 1 >= len(token) or token[index + 1] not in ("0", "1"):
            raise EngineStatePointerError(
                "invalid JSON Pointer escape in %r" % token
            )
        output.append("~" if token[index + 1] == "0" else "/")
        index += 2
    return "".join(output)


def _encode_pointer_token(token):
    return token.replace("~", "~0").replace("/", "~1")


def normalize_engine_state_pointer(key_path):
    """Accept ``runtime/foo`` for compatibility and emit canonical Pointer."""
    pointer = str("/" if key_path is None or key_path == "" else key_path).strip()
    if not pointer:
        pointer = "/"
    if not pointer.startswith("/"):
        pointer = "/" + pointer
    if pointer == "/":
        return "/", []
    parts = [_decode_pointer_token(token) for token in pointer[1:].split("/")]
    return "/" + "/".join(_encode_pointer_token(token) for token in parts), parts


def _set_parts(document, parts, value):
    if not parts:
        return copy.deepcopy(value)

    current = document
    for offset, token in enumerate(parts):
        last = offset == len(parts) - 1
        next_is_index = (
            not last
            and parts[offset + 1].isdigit()
            and not (
                len(parts[offset + 1]) > 1
                and parts[offset + 1].startswith("0")
            )
        )

        if isinstance(current, dict):
            if last:
                current[token] = copy.deepcopy(value)
                return document
            child = current.get(token)
            if child is None:
                child = [] if next_is_index else {}
                current[token] = child
            elif not isinstance(child, (dict, list)):
                raise EngineStatePointerError(
                    "cannot traverse scalar at /%s"
                    % "/".join(parts[: offset + 1])
                )
            current = child
            continue

        if isinstance(current, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
                raise EngineStatePointerError(
                    "array index must not contain leading zeroes or non-digits"
                )
            index = int(token)
            if index >= len(current):
                raise EngineStatePointerError("array index out of range")
            if last:
                current[index] = copy.deepcopy(value)
                return document
            child = current[index]
            if not isinstance(child, (dict, list)):
                raise EngineStatePointerError(
                    "cannot traverse scalar at /%s"
                    % "/".join(parts[: offset + 1])
                )
            current = child
            continue

        raise EngineStatePointerError(
            "cannot traverse scalar at /%s" % "/".join(parts[:offset])
        )
    return document


def update_engine_state_document(document, key_path, value):
    """Return a validated, deep-copied candidate; never mutate ``document``."""
    original = copy.deepcopy(document)
    current_schema = validate_engine_state(document)
    if not isinstance(document, dict):
        return {
            "ok": False,
            "stage": "validation",
            "document": original,
            "schema_valid": False,
            "schema_issues": current_schema["issues"],
            "error": "engine_state document must be a JSON object",
        }

    try:
        _, parts = normalize_engine_state_pointer(key_path)
        candidate = _set_parts(copy.deepcopy(document), parts, value)
    except (EngineStatePointerError, TypeError, ValueError) as exc:
        return {
            "ok": False,
            "stage": "validation",
            "document": original,
            "schema_valid": current_schema["valid"],
            "schema_issues": current_schema["issues"]
            + [_issue("$", "invalid_pointer", str(exc)[:200])],
            "error": str(exc),
        }

    schema = validate_engine_state(candidate)
    if not schema["valid"]:
        return {
            "ok": False,
            "stage": "validation",
            "document": original,
            "schema_valid": False,
            "schema_issues": schema["issues"],
            "error": "updated engine_state document failed schema validation",
        }
    return {
        "ok": True,
        "stage": "updated",
        "document": candidate,
        "schema_valid": True,
        "schema_issues": [],
        "error": None,
    }


def _resolve_codex_home(codex_home=None):
    value = (
        os.fspath(codex_home)
        if codex_home is not None
        else os.environ.get("CODEX_HOME") or os.fspath(_CODEX_FALLBACK)
    )
    return Path(value).expanduser().resolve()


def _resolve_db_path(db_path=None, codex_home=None):
    if db_path is None:
        return _resolve_codex_home(codex_home) / "shalou" / "memory.db"
    path = Path(db_path).expanduser().resolve()
    return path / "memory.db" if path.is_dir() else path


def _resolve_state_dir(state_dir=None):
    if state_dir is not None:
        return Path(state_dir).expanduser().resolve()
    dgen_home = os.environ.get("DGEN_HOME")
    if dgen_home:
        return Path(dgen_home).expanduser().resolve() / "var" / "state"
    if os.environ.get("CODEX_HOME"):
        return _resolve_codex_home() / "diegin" / "var" / "state"
    return _STATE_FALLBACK


def _sqlite_read_uri(path):
    return Path(path).resolve().as_uri() + "?mode=ro"


def _load_document_from_connection(con):
    try:
        row = con.execute(
            "SELECT text FROM memory_units WHERE space=? AND uid=?",
            (SPACE, DOC_UID),
        ).fetchone()
    except sqlite3.Error as exc:
        return {
            "status": "read_error",
            "document": None,
            "error": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
        }
    if not row or not row[0]:
        return {"status": "missing", "document": None, "error": None}
    try:
        document = json.loads(row[0])
    except (TypeError, ValueError) as exc:
        return {
            "status": "read_error",
            "document": None,
            "error": "invalid JSON: %s" % str(exc)[:200],
        }
    return {"status": "ok", "document": document, "error": None}


def _read_doc_result(db_path=None, codex_home=None):
    path = _resolve_db_path(db_path=db_path, codex_home=codex_home)
    if not path.is_file():
        return {
            "status": "read_error",
            "document": None,
            "error": "database missing: %s" % path,
            "db_path": path,
        }
    con = None
    try:
        con = sqlite3.connect(_sqlite_read_uri(path), uri=True, timeout=5)
        result = _load_document_from_connection(con)
    except sqlite3.Error as exc:
        result = {
            "status": "read_error",
            "document": None,
            "error": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
        }
    finally:
        if con is not None:
            con.close()
    result["db_path"] = path
    return result


def _read_doc(db_path=None):
    """Compatibility helper: return the raw document or ``None``."""
    result = _read_doc_result(db_path=db_path)
    return result["document"] if result["status"] == "ok" else None


def _legacy_result(pointer, state_dir=None, codex_home=None):
    try:
        canonical, parts = normalize_engine_state_pointer(pointer)
    except EngineStatePointerError as exc:
        return {
            "status": "legacy_error",
            "value": None,
            "legacy_file": None,
            "error": str(exc),
        }

    matches = []
    for prefix, filename, kind in _LEGACY:
        prefix_parts = normalize_engine_state_pointer(prefix)[1]
        if parts[: len(prefix_parts)] == prefix_parts:
            matches.append((len(prefix_parts), prefix_parts, filename, kind))
    if not matches:
        return {
            "status": "none",
            "value": None,
            "legacy_file": None,
            "error": None,
        }

    _, prefix_parts, filename, kind = max(matches, key=lambda item: item[0])
    if filename == "__shalou_flip_state__":
        path = _resolve_codex_home(codex_home) / "shalou" / "flip_state.json"
    else:
        path = Path(_resolve_state_dir(state_dir)) / filename
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            data = handle.read().strip() if filename.endswith(".txt") else json.load(handle)
    except FileNotFoundError:
        return {
            "status": "legacy_missing",
            "value": None,
            "legacy_file": str(path),
            "error": None,
        }
    except (OSError, ValueError) as exc:
        return {
            "status": "legacy_error",
            "value": None,
            "legacy_file": str(path),
            "error": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
        }

    if isinstance(data, dict) and kind:
        if kind not in data:
            return {
                "status": "legacy_missing",
                "value": None,
                "legacy_file": str(path),
                "error": None,
            }
        data = data[kind]
    tail = parts[len(prefix_parts) :]
    found, value = _walk_parts(data, tail)
    if not found:
        return {
            "status": "legacy_missing",
            "value": None,
            "legacy_file": str(path),
            "error": None,
        }
    return {
        "status": "legacy",
        "value": value,
        "legacy_file": str(path),
        "error": None,
    }


def _legacy(pointer, state_dir=None, codex_home=None):
    """Compatibility helper returning ``(value, legacy_file)``."""
    result = _legacy_result(
        pointer, state_dir=state_dir, codex_home=codex_home
    )
    return result["value"], result["legacy_file"]


def _base_read_result(default=None):
    return {
        "value": default,
        "source": "default",
        "found": False,
        "legacy_file": None,
        "read_status": "default",
        "schema_valid": None,
        "schema_issues": [],
        "error": None,
    }


def get_engine_state(
    key_path,
    default=None,
    *,
    db_path=None,
    codex_home=None,
    state_dir=None,
):
    """Read one pointer and distinguish ok/legacy/default/missing/read_error."""
    result = _base_read_result(default)
    try:
        canonical, parts = normalize_engine_state_pointer(key_path)
    except EngineStatePointerError as exc:
        result.update(
            {
                "source": "default",
                "read_status": "invalid_pointer",
                "schema_valid": False,
                "schema_issues": [_issue("$", "invalid_pointer", str(exc)[:200])],
                "error": str(exc),
            }
        )
        return result

    result["normalized_pointer"] = canonical
    read = _read_doc_result(db_path=db_path, codex_home=codex_home)
    if read["status"] == "read_error":
        result.update(
            {
                "source": "unavailable",
                "read_status": "read_error",
                "schema_valid": False,
                "schema_issues": [
                    _issue("$", "engine_state_read_error", read["error"])
                ],
                "error": read["error"],
            }
        )
        return result

    if read["status"] == "ok":
        document = read["document"]
        schema = validate_engine_state(document)
        result["schema_valid"] = schema["valid"]
        result["schema_issues"] = schema["issues"]
        if not schema["valid"]:
            result.update(
                {
                    "source": "engine_state",
                    "read_status": "schema_invalid",
                    "error": "authoritative engine_state failed schema validation",
                }
            )
            return result

        found, value = _walk_parts(document, parts)
        if found:
            result.update(
                {
                    "value": value,
                    "source": "engine_state",
                    "found": True,
                    "read_status": "ok",
                }
            )
            return result

    legacy = _legacy_result(
        canonical, state_dir=state_dir, codex_home=codex_home
    )
    if legacy["status"] == "legacy":
        result.update(
            {
                "value": legacy["value"],
                "source": "legacy",
                "found": True,
                "legacy_file": legacy["legacy_file"],
                "read_status": "legacy",
            }
        )
        return result
    result["legacy_file"] = legacy["legacy_file"]
    result["legacy_status"] = legacy["status"]
    if legacy["status"] == "legacy_error":
        result["error"] = legacy["error"]

    result["read_status"] = "missing" if read["status"] == "missing" else "default"
    if read["status"] == "missing":
        result["schema_valid"] = True
    return result


def _write_failure(stage, document, schema_valid, schema_issues, error):
    return {
        "ok": False,
        "stage": stage,
        "document": copy.deepcopy(document),
        "schema_valid": schema_valid,
        "schema_issues": list(schema_issues),
        "error": error,
    }


def mutate_engine_state(
    mutator,
    *,
    db_path=None,
    codex_home=None,
):
    """Apply a multi-field mutation atomically.

    ``mutator`` receives a deep-copied document and may mutate it. It may
    return a JSON-compatible context dictionary for the caller.
    """
    path = _resolve_db_path(db_path=db_path, codex_home=codex_home)
    if not path.is_file():
        return _write_failure(
            "read",
            None,
            False,
            [_issue("$", "engine_state_read_error", "database missing: %s" % path)],
            "database missing: %s" % path,
        )

    con = None
    current_document = None
    try:
        con = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
        con.execute("PRAGMA busy_timeout=10000")
        con.execute("BEGIN IMMEDIATE")
        loaded = _load_document_from_connection(con)
        if loaded["status"] == "read_error":
            con.rollback()
            return _write_failure(
                "read",
                None,
                False,
                [_issue("$", "engine_state_read_error", loaded["error"])],
                loaded["error"],
            )

        current_document = (
            loaded["document"] if loaded["status"] == "ok" else {}
        )
        candidate = copy.deepcopy(current_document)
        try:
            context = mutator(candidate) or {}
        except Exception as exc:
            con.rollback()
            return _write_failure(
                "mutation",
                current_document,
                validate_engine_state(current_document)["valid"],
                validate_engine_state(current_document)["issues"],
                "%s: %s" % (type(exc).__name__, str(exc)[:300]),
            )

        schema = validate_engine_state(candidate)
        if not schema["valid"]:
            con.rollback()
            return _write_failure(
                "validation",
                current_document,
                False,
                schema["issues"],
                "updated engine_state document failed schema validation",
            )

        changed = candidate != current_document
        if changed:
            encoded = json.dumps(
                candidate, ensure_ascii=False, indent=1, allow_nan=False
            )
            if loaded["status"] == "ok":
                cursor = con.execute(
                    "UPDATE memory_units SET text=? WHERE space=? AND uid=?",
                    (encoded, SPACE, DOC_UID),
                )
                if cursor.rowcount != 1:
                    raise sqlite3.IntegrityError(
                        "expected one engine_state row, updated %r"
                        % cursor.rowcount
                    )
            else:
                now = time.time()
                con.execute(
                    "INSERT INTO memory_units"
                    "(uid, space, text, source, timestamp, last_accessed) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (DOC_UID, SPACE, encoded, "diegin_engine_state", now, now),
                )
        con.commit()
        return {
            "ok": True,
            "stage": "committed",
            "document": copy.deepcopy(candidate),
            "schema_valid": True,
            "schema_issues": [],
            "error": None,
            "changed": bool(changed),
            "context": copy.deepcopy(context) if isinstance(context, dict) else {},
        }
    except (sqlite3.Error, TypeError, ValueError, OSError) as exc:
        if con is not None:
            try:
                con.rollback()
            except sqlite3.Error:
                pass
        error = "%s: %s" % (type(exc).__name__, str(exc)[:300])
        return _write_failure(
            "write",
            current_document,
            False,
            [_issue("$", "engine_state_write_error", error)],
            error,
        )
    finally:
        if con is not None:
            con.close()


def set_engine_state(
    key_path,
    value,
    *,
    db_path=None,
    codex_home=None,
):
    """Atomically update one pointer and return a schema-bearing result.

    ``BEGIN IMMEDIATE`` starts before the read, preventing concurrent writers
    from interleaving a stale read-modify-write. Validation or write failures
    roll back without changing the authoritative text.
    """
    path = _resolve_db_path(db_path=db_path, codex_home=codex_home)
    if not path.is_file():
        return _write_failure(
            "read",
            None,
            False,
            [_issue("$", "engine_state_read_error", "database missing: %s" % path)],
            "database missing: %s" % path,
        )

    con = None
    current_document = None
    try:
        con = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
        con.execute("PRAGMA busy_timeout=10000")
        con.execute("BEGIN IMMEDIATE")
        loaded = _load_document_from_connection(con)
        if loaded["status"] == "read_error":
            con.rollback()
            return _write_failure(
                "read",
                None,
                False,
                [_issue("$", "engine_state_read_error", loaded["error"])],
                loaded["error"],
            )

        current_document = (
            loaded["document"] if loaded["status"] == "ok" else {}
        )
        update = update_engine_state_document(current_document, key_path, value)
        if not update["ok"]:
            con.rollback()
            return _write_failure(
                "validation",
                current_document,
                update["schema_valid"],
                update["schema_issues"],
                update["error"],
            )

        candidate = update["document"]
        encoded = json.dumps(
            candidate, ensure_ascii=False, indent=1, allow_nan=False
        )
        if loaded["status"] == "ok":
            cursor = con.execute(
                "UPDATE memory_units SET text=? WHERE space=? AND uid=?",
                (encoded, SPACE, DOC_UID),
            )
            if cursor.rowcount != 1:
                raise sqlite3.IntegrityError(
                    "expected one engine_state row, updated %r"
                    % cursor.rowcount
                )
        else:
            now = time.time()
            con.execute(
                "INSERT INTO memory_units"
                "(uid, space, text, source, timestamp, last_accessed) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    DOC_UID,
                    SPACE,
                    encoded,
                    "diegin_engine_state",
                    now,
                    now,
                ),
            )
        con.commit()
        return {
            "ok": True,
            "stage": "committed",
            "document": copy.deepcopy(candidate),
            "schema_valid": True,
            "schema_issues": [],
            "error": None,
        }
    except (sqlite3.Error, TypeError, ValueError, OSError) as exc:
        if con is not None:
            try:
                con.rollback()
            except sqlite3.Error:
                pass
        error = "%s: %s" % (type(exc).__name__, str(exc)[:300])
        return _write_failure(
            "write",
            current_document,
            False,
            [_issue("$", "engine_state_write_error", error)],
            error,
        )
    finally:
        if con is not None:
            con.close()


if __name__ == "__main__":
    import sys

    key = sys.argv[1] if len(sys.argv) > 1 else "/"
    print(json.dumps(get_engine_state(key), ensure_ascii=False, indent=2)[:1200])
